import errno
import os
import stat
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.messages.storage.cookie import CookieStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, SimpleTestCase, TestCase
from procrastinate.exceptions import ConnectorException

from .management.commands.import_legacy import legacy_path
from .media import file_version
from .models import Collection, Membership, Tenant, Video
from .omni import chapters
from .uploads import publish_file, upload
from .views import byte_range


class MediaContractTests(SimpleTestCase):
    def test_publish_without_rename_support_keeps_the_existing_file(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            original = root / "clip.mp4"
            staged = root / ".dash2-upload"
            original.write_bytes(b"old")
            staged.write_bytes(b"new")
            with patch("library.uploads.renameat2", None):
                self.assertEqual(publish_file(staged, root, PurePosixPath("clip.mp4")), "clip (2).mp4")
            self.assertEqual(original.read_bytes(), b"old")
            self.assertEqual((root / "clip (2).mp4").read_bytes(), b"new")

    def test_video_ranges(self):
        self.assertEqual(byte_range("bytes=2-5", 8), (2, 5))
        self.assertEqual(byte_range("bytes=3-", 8), (3, 7))
        self.assertEqual(byte_range("bytes=-3", 8), (5, 7))
        self.assertEqual(byte_range("bytes=0-100", 8), (0, 7))
        for value in ("bytes=8-", "bytes=-0", "bytes=-", "bytes=0-2,4-7", "bytes=5-3"):
            self.assertIsNone(byte_range(value, 8), value)

    def test_v1_path_and_timestamp_precision(self):
        self.assertEqual(legacy_path(r"F:\Videos\Urlaub\Clip.mp4", "f:/videos/urlaub"), "Clip.mp4")
        self.assertIsNone(legacy_path("F:/Videos/anderer-bestand/Clip.mp4", "F:/Videos/Urlaub"))
        self.assertIsNone(legacy_path("../privat.mp4", ""))
        self.assertEqual(file_version(1024, 1250000040), file_version(1024, 1250000090))
        self.assertNotEqual(file_version(1024, 1250000040), file_version(1024, 1251000040))

    def test_chapter_offsets_and_invalid_ranges(self):
        result = {"duration": 3, "chapters": [
            {"start": 0.125, "end": 1.5, "title": "Hiking", "description": "On a path",
             "tags": {"actions": ["Hiking", "HIKING"]}},
            {"start": 1.5, "end": 3, "description": "At the lake"},
        ]}
        rows = chapters(result)
        self.assertEqual((rows[0]["start_ms"], rows[0]["end_ms"]), (125, 1500))
        self.assertEqual(rows[0]["tags"]["actions"], ["hiking"])
        result["chapters"][1]["start"] = 1.25
        with self.assertRaises(ValueError):
            chapters(result)


class TenantAccessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        account = get_user_model()
        cls.user = account.objects.create_user(username="viewer")
        cls.first = Tenant.objects.create(slug="first", name="First")
        cls.second = Tenant.objects.create(slug="second", name="Second")
        Membership.objects.create(user=cls.user, tenant=cls.first)
        first = Collection.objects.create(tenant=cls.first, name="First", folder="first")
        second = Collection.objects.create(tenant=cls.second, name="Second", folder="second")
        cls.video = Video.objects.create(
            collection=first, relative_path="visible.mp4", version="a" * 64, size_bytes=1
        )
        cls.private_video = Video.objects.create(
            collection=second, relative_path="private.mp4", version="b" * 64, size_bytes=1
        )

    def test_cross_tenant_video_and_updates(self):
        self.client.force_login(self.user)
        contents = self.client.get("/t/first/")
        self.assertContains(contents, "visible.mp4")
        self.assertNotContains(contents, "private.mp4")
        paths = (
            "/t/second/",
            f"/t/first/videos/{self.private_video.pk}/",
            f"/t/first/videos/{self.private_video.pk}/datei/",
            f"/t/first/videos/{self.private_video.pk}/poster/{self.private_video.version}/",
        )
        for path in paths:
            self.assertEqual(self.client.get(path).status_code, 404, path)
        self.assertEqual(self.client.post(
            f"/t/first/videos/{self.video.pk}/bewertung/", {"sterne": "5"}
        ).status_code, 404)


class SetupUploadTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        accounts = get_user_model()
        cls.admin = accounts.objects.create_superuser(username="admin")
        cls.editor = accounts.objects.create_user(username="editor")
        cls.viewer = accounts.objects.create_user(username="read-only")
        cls.tenant = Tenant.objects.create(slug="urlaub", name="Urlaub")
        other = Tenant.objects.create(slug="other", name="Other")
        cls.collection = Collection.objects.create(tenant=cls.tenant, name="Clips", folder="urlaub")
        cls.other = Collection.objects.create(tenant=other, name="Other", folder="_uploads/other")
        Membership.objects.create(user=cls.editor, tenant=cls.tenant, editor=True)
        Membership.objects.create(user=cls.viewer, tenant=cls.tenant)

    def test_only_successful_uploads_queue_analysis_once(self):
        from procrastinate.contrib.django.models import ProcrastinateJob
        from . import tasks

        with TemporaryDirectory() as directory, self.settings(
            VIDEOS_ROOT=Path(directory), PREVIEWS_ROOT=Path(directory) / "previews",
        ):
            root = Path(directory) / self.collection.folder
            root.mkdir()
            for name in ("first.mp4", "scan-only.mp4"):
                (root / name).write_bytes(b"video")

            def poster(source, destination, position, info):
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(b"jpeg")

            args = (str(self.tenant.pk), str(self.collection.pk))
            with patch("library.media.probe_video", return_value=(3000, {"width": 640})), patch(
                "library.media.create_preview", side_effect=poster
            ):
                tasks.scan(*args, auto_analyze=False)
                self.assertFalse(ProcrastinateJob.objects.exists())
                (root / "second.mp4").write_bytes(b"video")
                for name in ("first.mp4", "first.mp4", "second.mp4", "missing.mp4"):
                    tasks.index_upload(*args, name)
            jobs = ProcrastinateJob.objects.filter(queue_name="omni_v2", task_name="library.omni")
            self.assertEqual(jobs.count(), 2)
            self.assertCountEqual(
                Video.objects.filter(analyses__job_id__in=jobs.values("pk")).values_list("relative_path", flat=True),
                ["first.mp4", "second.mp4"],
            )

    def test_scan_form_defaults_to_analysis_and_allows_legacy_import(self):
        from django.urls import reverse
        from procrastinate.contrib.django.models import ProcrastinateJob

        self.client.force_login(self.editor)
        legacy = Collection.objects.create(tenant=self.tenant, name="Legacy", folder="legacy")
        for collection, data, expected in ((self.collection, {}, True), (legacy, {"skip_analysis": "on"}, False)):
            url = reverse("scan", args=[self.tenant.slug, collection.pk])
            self.assertEqual(self.client.post(url, data).status_code, 302)
            collection.refresh_from_db()
            job = ProcrastinateJob.objects.get(pk=collection.scan_job_id, task_name="library.scan")
            self.assertIs(job.args["auto_analyze"], expected)

    def test_scan_queues_each_available_version_once(self):
        from . import tasks
        from .models import Analysis

        with TemporaryDirectory() as directory, self.settings(
            VIDEOS_ROOT=Path(directory), PREVIEWS_ROOT=Path(directory) / "previews",
        ):
            root = Path(directory) / self.collection.folder
            root.mkdir()
            for name in ("old.mp4", "new.mp4", "broken.mp4"):
                (root / name).write_bytes(b"video")

            def poster(source, destination, position, info):
                if source.name == "broken.mp4":
                    raise ValueError("Invalid video")
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(b"jpeg")

            args = (str(self.tenant.pk), str(self.collection.pk))
            with patch("library.media.probe_video", return_value=(3000, {"width": 640})), patch(
                "library.media.create_preview", side_effect=poster
            ):
                tasks.index_video(self.tenant.pk, self.collection, "old.mp4")
                tasks.scan(*args)
                self.assertCountEqual(
                    Analysis.objects.values_list("video__relative_path", flat=True), ["old.mp4", "new.mp4"]
                )
                old = Analysis.objects.get(video__relative_path="old.mp4")
                old.job_id = None
                old.published = True
                old.save()
                tasks.scan(*args)
                self.assertEqual(Analysis.objects.count(), 2)
                (root / "old.mp4").write_bytes(b"changed")
                tasks.scan(*args)
                self.assertEqual(Analysis.objects.count(), 3)
                self.assertEqual(old.video.analyses.values("version").distinct().count(), 2)

    def test_setup_only_allows_superuser(self):
        self.client.force_login(self.editor)
        self.assertEqual(self.client.get("/verwaltung/").status_code, 404)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get("/verwaltung/"), "Bestand und Zugang speichern")
        response = self.client.post("/verwaltung/", {
            "action": "library", "library-tenant": "urlaub", "library-tenant_name": "Urlaub",
            "library-collection": "Clips", "library-folder": "urlaub",
            "library-user": "read-only", "library-editor": "on",
        })
        self.assertRedirects(response, "/verwaltung/")
        self.assertTrue(Membership.objects.get(user=self.viewer, tenant=self.tenant).editor)

    def test_upload_saves_in_the_collection_folder_without_overwriting(self):
        upload_url = "/t/urlaub/videos/upload/"
        with TemporaryDirectory() as directory:
            root = Path(directory)
            collection = root / self.collection.folder
            collection.mkdir()
            (collection / "clip.mp4").write_bytes(b"existing")
            with self.settings(VIDEOS_ROOT=root, UPLOADS_ROOT=root, UPLOAD_SUBDIR="."):
                self.client.force_login(self.viewer)
                self.assertEqual(self.client.get(upload_url).status_code, 404)
                self.client.force_login(self.editor)

                def send(collection, *contents):
                    return self.client.post(upload_url, {
                        "collection": collection.pk,
                        "video": [SimpleUploadedFile("clip.mp4", value) for value in contents],
                    })

                with patch("library.uploads.index_upload.defer") as defer:
                    self.assertEqual(send(self.other, b"wrong tenant").status_code, 404)
                    self.assertEqual(send(self.collection, b"first", b"second").status_code, 302)
                    self.assertEqual(
                        [call.kwargs["relative"] for call in defer.call_args_list],
                        ["clip (2).mp4", "clip (3).mp4"],
                    )
                    self.assertEqual({file.name: file.read_bytes() for file in collection.iterdir()}, {
                        "clip.mp4": b"existing", "clip (2).mp4": b"first", "clip (3).mp4": b"second",
                    })

    def test_upload_can_share_just_one_collection_folder(self):
        upload_url = "/t/urlaub/videos/upload/"
        disallowed = Collection.objects.create(tenant=self.tenant, name="Archiv", folder="archiv")
        self.client.force_login(self.editor)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            collection = root / self.collection.folder
            collection.mkdir()
            with self.settings(VIDEOS_ROOT=root, UPLOADS_ROOT=collection, UPLOAD_SUBDIR="urlaub"):
                response = self.client.get(f"{upload_url}?bestand={self.collection.pk}")
                self.assertContains(response, f'value="{self.collection.pk}" selected')
                self.assertNotContains(response, str(disallowed.pk))
                for target, status in ((disallowed, 404), (self.collection, 302)):
                    with patch("library.uploads.index_upload.defer"):
                        self.assertEqual(self.client.post(upload_url, {
                            "collection": target.pk, "video": SimpleUploadedFile("urlaub.mp4", b"clip"),
                        }).status_code, status)
                self.assertEqual((collection / "urlaub.mp4").read_bytes(), b"clip")

    def test_batch_keeps_successes_and_reports_each_failure(self):
        self.client.force_login(self.editor)
        url = "/t/urlaub/videos/upload/"
        files = [
            SimpleUploadedFile("not-a-video.txt", b"text"),
            SimpleUploadedFile("stored.mp4", b"first"),
            SimpleUploadedFile("queued.mp4", b"second"),
        ]
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with self.settings(VIDEOS_ROOT=root, UPLOADS_ROOT=root, UPLOAD_SUBDIR="."):
                with patch("library.uploads.index_upload.defer", side_effect=[ConnectorException(), 123]) as defer:
                    response = self.client.post(url, {"collection": self.collection.pk, "video": files}, follow=True)
                self.assertContains(response, "2 Videos gespeichert.")
                self.assertContains(response, "not-a-video.txt")
                self.assertContains(response, "Importauftrag fehlt für stored.mp4")
                self.assertContains(response, "multiple")
                self.assertEqual([call.kwargs["relative"] for call in defer.call_args_list], ["stored.mp4", "queued.mp4"])
                self.assertEqual({file.name for file in (root / self.collection.folder).iterdir()}, {"stored.mp4", "queued.mp4"})

    def test_upload_has_no_request_or_file_size_limit(self):
        request = RequestFactory().post("/t/urlaub/videos/upload/", {
            "collection": self.collection.pk, "video": SimpleUploadedFile("large.mp4", b"clip"),
        })
        # Simulate the size reported by the HTTP and multipart layers without allocating gigabytes.
        size = 9 * 1024**3
        request.FILES["video"].size = size
        request.META["CONTENT_LENGTH"] = str(size + 1024)
        request.user = self.editor
        request._dont_enforce_csrf_checks = True
        request._messages = CookieStorage(request)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with self.settings(VIDEOS_ROOT=root, UPLOADS_ROOT=root, UPLOAD_SUBDIR="."):
                with patch("library.uploads.index_upload.defer") as defer:
                    self.assertEqual(upload(request, self.tenant.slug).status_code, 302)
                defer.assert_called_once()
                self.assertEqual((root / self.collection.folder / "large.mp4").read_bytes(), b"clip")

    def test_browser_windows_path_reaches_nas_with_only_the_filename(self):
        self.client.force_login(self.editor)
        name = r"Z:\Bilder Eigene\2026-08-00 Schweden Dänemark\S25\08\20260812_085248.mp4"
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with self.settings(VIDEOS_ROOT=root, UPLOADS_ROOT=root, UPLOAD_SUBDIR="."):
                with patch("library.uploads.index_upload.defer") as defer:
                    result = self.client.post("/t/urlaub/videos/upload/", {
                        "collection": self.collection.pk, "video": SimpleUploadedFile(name, b"clip"),
                    })
                self.assertEqual(result.status_code, 302)
                self.assertEqual(defer.call_args.kwargs["relative"], "20260812_085248.mp4")
                self.assertEqual(list((root / self.collection.folder).iterdir()), [
                    root / self.collection.folder / "20260812_085248.mp4"
                ])

    def test_upload_reports_nas_permissions_and_logs_the_underlying_error(self):
        self.client.force_login(self.editor)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with self.settings(VIDEOS_ROOT=root, UPLOADS_ROOT=root, UPLOAD_SUBDIR="."):
                with patch("library.uploads.move_without_overwrite", side_effect=PermissionError(errno.EACCES, "NAS denied write")):
                    with self.assertLogs("library.uploads", level="WARNING") as logs:
                        result = self.client.post("/t/urlaub/videos/upload/", {
                            "collection": self.collection.pk, "video": SimpleUploadedFile("clip.mp4", b"clip"),
                        })
                self.assertContains(result, "keine Schreibrechte im NAS-Zielordner", status_code=503)
                self.assertIn("NAS denied write", " ".join(logs.output))
                self.assertEqual(list((root / self.collection.folder).iterdir()), [])


class ScenePreviewTests(TestCase):
    def setUp(self):
        from .models import Analysis, Chapter

        self.user = get_user_model().objects.create_user(username="editor")
        self.tenant = Tenant.objects.create(slug="test", name="Test")
        Membership.objects.create(user=self.user, tenant=self.tenant, editor=True)
        self.collection = Collection.objects.create(tenant=self.tenant, folder="clips", name="Clips")
        self.video = Video.objects.create(collection=self.collection, relative_path="test.mp4",
                                          version="a" * 64, size_bytes=1)
        self.run = Analysis.objects.create(video=self.video, published=True, version=self.video.version)
        self.chapter = Chapter.objects.create(analysis=self.run, position=1, start_ms=0, end_ms=1000)
        self.client.force_login(self.user)

    def test_repair_queues_only_one_media_job(self):
        from django.urls import reverse
        from procrastinate.contrib.django.models import ProcrastinateJob

        url = reverse("scan", args=[self.tenant.slug, self.collection.pk])
        for _ in range(2):
            self.assertEqual(self.client.post(url, {"action": "previews"}).status_code, 302)
        job = ProcrastinateJob.objects.get()
        self.assertEqual((job.queue_name, job.task_name), ("media", "library.repair_previews"))

    def test_missing_source_is_reported(self):
        from .tasks import chapter_previews, repair_previews

        with TemporaryDirectory() as directory, self.settings(VIDEOS_ROOT=Path(directory),
                                                              PREVIEWS_ROOT=Path(directory)):
            with self.assertLogs("library.tasks", level="WARNING"):
                with self.assertRaises(OSError):
                    chapter_previews(self.tenant.pk, self.run.pk)
                repair_previews(self.tenant.pk, self.collection.pk)
            self.collection.refresh_from_db()
            self.assertIn("1 fehlgeschlagen", self.collection.scan_note)

    def test_hdr_upgrade_and_on_demand_playback(self):
        import shutil
        import subprocess
        from django.urls import reverse
        from procrastinate.contrib.django.models import ProcrastinateJob
        from . import media, tasks

        if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
            self.skipTest("FFmpeg/FFprobe fehlt")
        with TemporaryDirectory() as directory, self.settings(
            VIDEOS_ROOT=Path(directory), PREVIEWS_ROOT=Path(directory) / "previews",
        ):
            source = media.source_path(self.video)
            source.parent.mkdir()
            subprocess.run([
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=128x72:duration=1",
                "-c:v", "libx264", "-threads", "1", "-bsf:v",
                "h264_metadata=colour_primaries=9:transfer_characteristics=16:matrix_coefficients=9",
                str(source),
            ], check=True)
            self.video.version = self.run.version = media.fingerprint(source)[0]
            self.video.poster_ms = 250
            self.video.video_info = {"range": "HDR · PQ"}
            self.video.save()
            self.run.save()
            self.chapter.preview_ms = 500
            self.chapter.save()
            paths = [media.preview_path(self.tenant.pk, self.video.pk, self.video.version, ms)
                     for ms in (250, 500)]
            for ms, path in zip((250, 500), paths):
                media.create_preview(source, path, ms)
            before = [path.read_bytes() for path in paths]
            tasks.fill_video_info(self.tenant.pk, [self.video.pk])
            self.video.refresh_from_db()
            self.assertEqual(self.video.video_info["transfer"], "smpte2084")
            for path, old in zip(paths, before):
                self.assertTrue(path.read_bytes().startswith(b"\xff\xd8"))
                self.assertNotEqual(path.read_bytes(), old)
            with patch("library.media.create_preview") as create:
                tasks.fill_video_info(self.tenant.pk, [self.video.pk])
                create.assert_not_called()
            self.assertFalse(ProcrastinateJob.objects.exists())
            args = [self.tenant.slug, self.video.pk]
            detail = reverse("video", args=args)
            self.assertContains(self.client.get(detail), "SDR-Vorschau erstellen")
            for _ in range(2):
                self.assertEqual(self.client.post(reverse("start-sdr", args=args)).status_code, 302)
            job = ProcrastinateJob.objects.get(task_name="library.sdr_copy")
            tasks.sdr_copy(**job.args)
            sdr = media.sdr_path(self.tenant.pk, self.video)
            self.assertEqual(media.probe_video(sdr)[1]["range"], "SDR")
            self.assertEqual(media.fingerprint(source)[0], self.video.version)
            self.assertContains(self.client.get(detail + "?farbe=sdr"), "datei/?farbe=sdr")
            url = reverse("stream", args=args) + "?farbe=sdr"
            response = self.client.get(url, HTTP_RANGE="bytes=4-15")
            self.assertEqual(response.status_code, 206)
            self.assertEqual(b"".join(response.streaming_content), sdr.read_bytes()[4:16])

    def test_extract_and_restore_scene_jpeg(self):
        import shutil
        import subprocess
        from django.urls import reverse
        from . import media, tasks

        if not shutil.which("ffmpeg"):
            self.skipTest("FFmpeg fehlt")
        with TemporaryDirectory() as directory, self.settings(
            VIDEOS_ROOT=Path(directory), PREVIEWS_ROOT=Path(directory) / "previews",
        ):
            source = media.source_path(self.video)
            source.parent.mkdir()
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "testsrc2=size=128x72:duration=1", "-c:v", "mpeg4", str(source)], check=True)
            self.video.version = self.run.version = media.fingerprint(source)[0]
            self.video.save()
            self.run.save()
            tasks.chapter_previews(self.tenant.pk, self.run.pk)
            self.chapter.refresh_from_db()
            self.assertEqual(self.chapter.preview_ms, 500)
            path = media.preview_path(self.tenant.pk, self.video.pk, self.video.version, 500)
            self.assertTrue(path.read_bytes().startswith(b"\xff\xd8"))
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)
                path.chmod(0o600)
            with patch("library.media.create_preview") as create:
                tasks.repair_previews(self.tenant.pk, self.collection.pk)
                create.assert_not_called()
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)
            for empty in (False, True):
                path.unlink()
                if empty:
                    path.touch()
                tasks.repair_previews(self.tenant.pk, self.collection.pk)
                response = self.client.get(reverse("scene-preview", args=[self.tenant.slug, self.chapter.pk]))
                self.assertEqual(response.status_code, 200)
                self.assertTrue(b"".join(response.streaming_content).startswith(b"\xff\xd8"))


class AnalysisFeatureTests(TestCase):
    def setUp(self):
        self.editor = get_user_model().objects.create_user(username="trip")
        self.tenant = Tenant.objects.create(name="Trip", slug="trip")
        Membership.objects.create(user=self.editor, tenant=self.tenant, editor=True)
        self.collection = Collection.objects.create(tenant=self.tenant, name="Trip", folder="trip")
        self.video = Video.objects.create(
            collection=self.collection, relative_path="coast.mp4", size_bytes=12, version="v1",
            duration_ms=125100, video_info={"width": 3840, "height": 2160, "range": "HDR · PQ"},
        )
        self.client.force_login(self.editor)

    def test_badges_and_transcript(self):
        from .models import Analysis

        response = self.client.get("/t/trip/")
        for text in ("02:05", "3840 × 2160", "HDR · PQ", "Nicht analysiert", "Urlaub &amp; Schnitt"):
            self.assertContains(response, text)
        run = Analysis.objects.create(video=self.video, version="v1", published=True, payload={
            "transcript": {"segments": [{"start_ms": 65432, "end_ms": 67000, "language": "de",
                                         "text": "Am Meer", "speaker": "Sprecher 1"}]},
        })
        self.assertContains(self.client.get("/t/trip/"), "✓ Analysiert")
        response = self.client.get(f"/t/trip/videos/{self.video.pk}/")
        for text in ('data-seek="65432"', "01:05.432", "Am Meer", "DE", "Sprecher 1"):
            self.assertContains(response, text)
        run.version = "old"
        run.save()
        self.assertNotContains(self.client.get("/t/trip/"), "✓ Analysiert")

    def test_bulk_across_pages_uses_filters_and_scopes(self):
        from procrastinate.contrib.django.models import ProcrastinateJob
        from . import tasks, omni
        from .models import Analysis

        Video.objects.bulk_create([
            Video(collection=self.collection, relative_path=f"trip{i}.mp4", size_bytes=1, version="v1")
            for i in range(25)
        ])
        other = Collection.objects.create(tenant=Tenant.objects.create(slug="else"), folder="other")
        Video.objects.create(collection=other, relative_path="trip.mp4", size_bytes=1, version="v1")
        url = "/t/trip/videos/analyse/"
        self.assertEqual(self.client.post(url, {"scope": "all", "model": "invalid"}).status_code, 400)
        self.assertEqual(self.client.post(url, {"scope": "all", "prompt": "invalid"}).status_code, 400)
        self.assertEqual(self.client.post(url, {
            "scope": "all", "q": "trip", "prompt": "chapter-index-v1", "model": omni.MODEL,
        }).status_code, 302)
        job = ProcrastinateJob.objects.get(task_name="library.queue_batch")
        tasks.queue_batch(**job.args)
        tasks.queue_batch(**job.args)
        self.assertEqual(Analysis.objects.count(), 25)
        self.assertEqual(Analysis.objects.filter(
            video__collection=self.collection, model=omni.MODEL, prompt_version="chapter-index-v1"
        ).count(), 25)
        self.assertContains(self.client.get("/t/trip/"), "In Arbeit")
        self.assertEqual(self.client.post(url, {"videos": [self.video.pk]}).status_code, 302)
        self.assertEqual(self.video.analyses.get().prompt_version, omni.PROMPT_VERSION)

    def test_metadata_refresh_never_queues_analysis(self):
        from . import tasks
        self.video.video_info = {}
        self.video.save()
        with patch("library.media.fingerprint", return_value=("v1", 12)), patch(
            "library.media.probe_video", return_value=(None, {"range": "SDR"})
        ):
            tasks.fill_video_info(str(self.tenant.pk), [str(self.video.pk)])
        self.video.refresh_from_db()
        self.assertEqual(self.video.video_info["range"], "SDR")
        self.assertEqual(self.video.duration_ms, 125100)
        self.assertFalse(self.video.analyses.exists())


class LocalMediaTests(SimpleTestCase):
    def test_display_filters(self):
        from .media import display_filter

        for transfer in ("smpte2084", "arib-std-b67"):
            graph = display_filter({"transfer": transfer})
            self.assertIn(f"tin={transfer}", graph)
            self.assertIn("tonemap=mobius", graph)
        for transfer in ("bt709", "unknown", None):
            self.assertNotIn("tonemap", display_filter({"transfer": transfer}))

    def test_transfer_metadata(self):
        import json
        from .media import probe_video
        for transfer, expected in (("smpte2084", "HDR · PQ"), ("arib-std-b67", "HDR · HLG"),
                                   ("bt709", "SDR"), ("unknown", "HDR ?")):
            with patch("library.media.subprocess.run") as run:
                run.return_value.stdout = json.dumps({
                    "streams": [{"duration": "N/A", "color_transfer": transfer}],
                    "format": {"duration": "1.25"},
                })
                duration, info = probe_video(Path("test.mp4"))
                self.assertEqual((duration, info["range"]), (1250, expected))

    def test_german_fields_and_speakers(self):
        from types import SimpleNamespace
        from . import speech, wemm

        row = wemm.chapter({"start": 0, "stop": 2, "text":
            "Am See | Ein Boot legt ab. | Handlungen: Abfahrt | Objekte: Boot | Personen: keine | Umgebung: See"}, 2)
        self.assertEqual(row["tags"]["objects"], ["boot"])
        self.assertEqual(row["missing_fields"], [])
        with patch("library.speech.recognizer") as model, patch("library.speech.read_audio", return_value=range(64000)):
            model.return_value.transcribe.return_value = ([
                SimpleNamespace(start=0, end=1.2, text="Hallo"),
                SimpleNamespace(start=2, end=3.8, text="Hello"),
            ], SimpleNamespace(language="de"))
            model.return_value.detect_language.side_effect = [("de", .8, []), ("en", .9, [])]
            with patch.dict("os.environ", {"DIARIZATION_MODEL": ""}):
                rows = speech.transcribe(None, lambda _: None)["segments"]
        speech.assign_speakers(rows, [(SimpleNamespace(start=0, end=2.1), "a"),
                                      (SimpleNamespace(start=2.1, end=4), "b")])
        self.assertEqual(rows[1], {"start_ms": 2000, "end_ms": 3800, "language": "en",
                                   "speaker": "Sprecher 2", "text": "Hello"})
        self.assertTrue(speech.extract(None, None, True)["silent"])


class AnalysisHistoryTests(TestCase):
    def setUp(self):
        from django.urls import reverse
        from django.utils import timezone
        from .models import Analysis, Chapter

        self.account = get_user_model().objects.create_user(username="history")
        tenant = Tenant.objects.create(slug="urlaub", name="Urlaub")
        self.member = Membership.objects.create(user=self.account, tenant=tenant, editor=True)
        collection = Collection.objects.create(tenant=tenant, folder="clips")
        self.video = Video.objects.create(collection=collection, relative_path="test.mp4",
                                          version="version1", size_bytes=123)
        self.runs = []
        for i, label in enumerate(("Küste", "Strand")):
            run = Analysis.objects.create(
                video=self.video, version=self.video.version, published=bool(i), finished_at=timezone.now(),
                model=f"Modell {i}", prompt_version=f"prompt-{i}", payload={
                    "prompt": f"Anweisung {i}", "total_seconds": 15,
                    "transcript": {"segments": [{"start_ms": 1000, "end_ms": 2000, "language": "de",
                                                  "text": f"Gespräch {i}"}]},
                },
            )
            Chapter.objects.create(analysis=run, position=1, title=label, description=f"Beschreibung {i}",
                                   tags={"objects": [f"Objekt {i}"]}, start_ms=1000+i*500, end_ms=4000,
                                   preview_ms=2700+i)
            self.runs.append(run)
        self.old, self.active = self.runs
        self.client.force_login(self.account)
        self.detail = reverse("video", args=[tenant.slug, self.video.pk])
        self.activate = reverse("activate-analysis", args=[tenant.slug, self.video.pk, self.old.pk])
        self.search = reverse("scenes", args=[tenant.slug])

    def test_compare_without_republishing(self):
        response = self.client.get(self.detail)
        self.assertContains(response, "Gespräch 1")
        self.assertNotContains(response, "Gespräch 0")
        response = self.client.get(self.detail, {"analyse": self.old.pk})
        self.assertContains(response, "Küste")
        self.assertNotContains(response, "Strand")
        self.assertContains(response, "Gespräch 0")
        self.assertNotContains(response, "Gespräch 1")
        response = self.client.get(self.detail, {
            "analyse": self.old.pk, "vergleich": self.active.pk, "kapitel": self.active.chapters.get().pk,
        })
        for i in (0, 1):
            for prefix in ("Anweisung", "Beschreibung", "Gespräch", "Objekt"):
                self.assertContains(response, f"{prefix} {i}")
        self.assertContains(response, "A · Modell 0")
        self.assertContains(response, "B · Modell 1")
        self.assertContains(response, "#t=1.500")
        self.assertContains(response, f"vergleich={self.active.pk}&amp;kapitel=")
        self.assertNotContains(self.client.get(self.search), "Küste")
        self.assertEqual(self.video.analyses.get(published=True), self.active)

    def test_activation_is_reversible_and_does_not_run_analysis(self):
        from django.urls import reverse
        from procrastinate.contrib.django.models import ProcrastinateJob

        self.assertEqual(self.client.get(self.activate).status_code, 405)
        for run in self.runs:
            url = reverse("activate-analysis", args=["urlaub", self.video.pk, run.pk])
            self.assertRedirects(self.client.post(url), self.detail)
            self.assertEqual(self.video.analyses.get(published=True), run)
            self.assertContains(self.client.get(self.search), run.chapters.get().title)
            self.assertEqual(self.video.analyses.count(), 2)
        self.assertFalse(ProcrastinateJob.objects.exists())

    def test_invalid_archive_access_and_editor_rights(self):
        from django.urls import reverse
        from .models import Analysis

        pending = Analysis.objects.create(video=self.video, version=self.video.version)
        other = Video.objects.create(collection=self.video.collection, relative_path="other.mp4",
                                     version=self.video.version, size_bytes=1)
        unrelated = Analysis.objects.create(video=other, version=other.version, finished_at=self.old.finished_at)
        self.old.version = "different"
        self.old.save()
        for run in (pending, unrelated, self.old):
            self.assertEqual(self.client.get(self.detail, {"vergleich": run.pk}).status_code, 404)
            url = reverse("activate-analysis", args=["urlaub", self.video.pk, run.pk])
            self.assertEqual(self.client.post(url).status_code, 404)
        self.old.version = self.video.version
        self.old.save()
        self.member.editor = False
        self.member.save()
        response = self.client.get(self.detail, {"analyse": self.old.pk})
        self.assertContains(response, "Küste")
        self.assertNotContains(response, "Als aktiv festlegen")
        self.assertEqual(self.client.post(self.activate).status_code, 404)
        self.assertEqual(self.video.analyses.get(published=True), self.active)

    def test_archived_preview_is_scoped_to_the_current_file(self):
        from django.urls import reverse
        from .media import preview_path

        chapter = self.old.chapters.get()
        url = reverse("scene-preview", args=["urlaub", chapter.pk])
        with TemporaryDirectory() as folder, self.settings(PREVIEWS_ROOT=Path(folder)):
            path = preview_path(self.member.tenant_id, self.video.pk, self.video.version, chapter.preview_ms)
            path.parent.mkdir(parents=True)
            path.write_bytes(b"jpeg")
            response = self.client.get(url)
            self.assertEqual(b"".join(response.streaming_content), b"jpeg")
            self.video.version = "version2"
            self.video.save()
            self.assertEqual(self.client.get(url).status_code, 404)


class GermanWorkerTests(SimpleTestCase):
    def test_runtime_default_does_not_replace_selected_prompt(self):
        from unittest.mock import Mock
        from . import wemm

        runtime = Mock()
        runtime.configure_sections.side_effect = lambda meta: meta.update(prompt="Default English prompt")
        meta = {"seconds": 12, "silent_source": True}
        wemm.configure_prompt(runtime, meta, wemm.HOLIDAY_PROMPT)
        self.assertIn("ausschließlich auf Deutsch", meta["prompt"])
        self.assertIn("stumm", meta["prompt"])
        self.assertNotIn("English", meta["prompt"])
        self.assertTrue(meta["german"])
        wemm.configure_prompt(runtime, meta, wemm.PROMPT)
        self.assertIn("English chapter index", meta["prompt"])
        self.assertFalse(meta["german"])

    def test_english_chapters_trigger_german_retry(self):
        import json
        from unittest.mock import Mock
        from . import wemm

        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "verified").touch()
            meta = {"prompt": wemm.HOLIDAY_PROMPT, "german": True, "seconds": 8,
                    "section_limits": [0], "timeline_end": 8}
            (root / "job.json").write_text(json.dumps(meta))
            runtime = Mock(HOME=root, BIN=root / "verified", MODELS={wemm.MODEL: root}, MAX_CONTEXT=1000)
            runtime.context_for.return_value = 100
            runtime.gpu_plan.return_value = [1]
            runtime.parse_sections.side_effect = lambda answer, bounds: [{"start": 0, "stop": 8, "text": answer}]
            english = "Beach | The camera shows a beach. | Actions: walking | Objects: sand | People: none | Setting: beach"
            german = "Strand | Die Kamera zeigt einen Strand. | Handlungen: gehen | Objekte: Sand | Personen: keine | Umgebung: Strand"
            runtime.infer.side_effect = [{"answer": text, "end": "stop"} for text in (english, german)]
            with patch.object(wemm, "load_runtime", return_value=runtime), patch.dict(os.environ):
                wemm.infer_linux(root)
                result = json.loads((root / "result.json").read_text())
                self.assertIn("Korrektur", result["prompt"])
                self.assertEqual(result["chapters"][0]["tags"]["setting"], ["strand"])
                self.assertEqual(result["attempts"], 2)
                runtime.infer.side_effect = [{"answer": english, "end": "stop"} for _ in range(2)]
                with self.assertRaises(wemm.LanguageError):
                    wemm.infer_linux(root)

    def test_language_refinement_failure_preserves_spoken_text(self):
        from types import SimpleNamespace
        from . import speech

        with patch("library.speech.recognizer") as model, patch("library.speech.read_audio", return_value=range(48000)), \
                patch.dict(os.environ, {"DIARIZATION_MODEL": ""}), self.assertLogs("library.speech"):
            model.return_value.transcribe.return_value = ([
                SimpleNamespace(start=.25, end=2, text="Guten Morgen"),
            ], SimpleNamespace(language="de"))
            model.return_value.detect_language.side_effect = RuntimeError("unavailable")
            result = speech.extract(None, lambda _: None, False)
        self.assertEqual(result["segments"][0]["text"], "Guten Morgen")
        self.assertEqual(result["segments"][0]["language"], "de")

    def test_missing_model_explained_without_leaking_paths(self):
        from . import speech
        with patch.object(speech, "read_audio", return_value=[]), self.assertLogs("library.speech"), \
                patch.object(speech, "recognizer", side_effect=RuntimeError("/private/path")):
            result = speech.extract(None, lambda _: None, False)
        self.assertTrue(result["failed"])
        self.assertIn("ASR_MODEL", result["reason"])
        self.assertNotIn("/private/path", result["reason"])


class TranscriptRepairTests(TestCase):
    def test_only_transcript_preserves_existing_analysis(self):
        from django.urls import reverse
        from django.utils import timezone
        from procrastinate.contrib.django.models import ProcrastinateJob
        from . import tasks
        from .models import Analysis

        user = get_user_model().objects.create_user(username="transcript")
        tenant = Tenant.objects.create(slug="test")
        membership = Membership.objects.create(user=user, tenant=tenant)
        collection = Collection.objects.create(tenant=tenant, folder="clips")
        video = Video.objects.create(collection=collection, relative_path="clip.mp4", size_bytes=1, version="v1")
        run = Analysis.objects.create(video=video, version=video.version, published=True, finished_at=timezone.now(),
                                      payload={"prompt": "original", "transcript": {"failed": True}})
        self.client.force_login(user)
        url = reverse("start-transcript", args=[tenant.slug, video.pk, run.pk])
        self.assertEqual(self.client.post(url).status_code, 404)
        membership.editor = True
        membership.save()
        self.assertContains(self.client.get(reverse("video", args=[tenant.slug, video.pk])), "Nur Transkript erstellen")
        for _ in range(2):
            self.assertContains(self.client.post(url, follow=True), "Transkription auf Bellatrix angefordert")
        job = ProcrastinateJob.objects.get()
        self.assertEqual((job.queue_name, job.task_name), ("omni_v2", "library.transcribe"))
        with patch("library.media.fingerprint", return_value=("v1", 1)), \
                patch("library.speech.extract", return_value={"segments": [{"text": "Hallo"}]}), \
                patch("library.omni.analyze") as analyze:
            tasks.transcribe_run(**job.args)
            analyze.assert_not_called()
        run.refresh_from_db()
        self.assertTrue(run.published)
        self.assertEqual(run.payload["prompt"], "original")
        self.assertEqual(run.payload["transcript"]["segments"][0]["text"], "Hallo")


class JobRemovalTests(TestCase):
    def setUp(self):
        from . import tasks

        self.account = get_user_model().objects.create_user(username="jobs")
        self.tenant = Tenant.objects.create(slug="test", name="Test")
        self.member = Membership.objects.create(user=self.account, tenant=self.tenant, editor=True)
        self.collection = Collection.objects.create(tenant=self.tenant, name="Test", folder="clips")
        self.video = Video.objects.create(collection=self.collection, relative_path="coast.mp4",
                                          version="v1", size_bytes=123)
        tasks.enqueue_analysis(self.tenant.pk, self.video)
        self.run = self.video.analyses.get()
        self.client.force_login(self.account)
        self.url = "/t/test/auftraege/"
        self.remove = f"{self.url}{self.run.job_id}/loeschen/"
        self.clear = self.url + "leeren/"

    def test_remove_single_waiting_job_and_requeue(self):
        from procrastinate.contrib.django.models import ProcrastinateJob
        from . import tasks

        self.assertContains(self.client.get(self.url), self.remove)
        self.assertEqual(self.client.get(self.remove).status_code, 405)
        self.assertContains(self.client.post(self.remove, follow=True), "Auftrag gelöscht")
        self.assertFalse(ProcrastinateJob.objects.filter(pk=self.run.job_id).exists())
        self.assertFalse(self.video.analyses.exists())
        self.assertTrue(tasks.enqueue_analysis(self.tenant.pk, self.video))

    def test_clear_across_pages_protects_new_running_and_other_tenant_jobs(self):
        from django.db import connection
        from procrastinate.contrib.django.models import ProcrastinateJob
        from . import tasks

        def batch(tenant):
            return tasks.queue_batch.defer(tenant_id=str(tenant.pk), ids=[], options={})

        other = batch(Tenant.objects.create(slug="other"))
        self.client.post(f"{self.url}{other}/loeschen/")
        for _ in range(105):
            batch(self.tenant)
        tasks.enqueue_scan(self.tenant.pk, self.collection)
        preview = self.client.post(self.clear)
        self.assertContains(preview, "107 wartende Aufträge löschen")
        self.assertEqual(ProcrastinateJob.objects.count(), 108)
        later = batch(self.tenant)
        # Simulate pickup between displaying the confirmation and the final POST.
        with connection.cursor() as cursor:
            cursor.execute("UPDATE procrastinate_jobs SET status='doing' WHERE id=%s", [self.run.job_id])
        self.client.post(self.remove)
        response = self.client.post(self.clear, {"confirm": "yes", "through": preview.context["through"]}, follow=True)
        self.assertContains(response, "Wartende Aufträge gelöscht: 106")
        self.assertCountEqual(ProcrastinateJob.objects.values_list("pk", flat=True),
                              [self.run.job_id, later, other])
        self.assertFalse(ProcrastinateJob.objects.get(pk=self.run.job_id).abort_requested)
        self.collection.refresh_from_db()
        self.assertIsNone(self.collection.scan_job_id)
        self.assertEqual(self.video.analyses.get(), self.run)

    def test_reader_cannot_delete(self):
        self.member.editor = False
        self.member.save()
        self.assertNotContains(self.client.get(self.url), self.remove)
        for url in (self.remove, self.clear, f"{self.url}verlauf/{self.run.pk}/entfernen/"):
            self.assertEqual(self.client.post(url).status_code, 404)
        self.assertTrue(self.video.analyses.exists())

    def test_remove_from_history_preserves_results(self):
        from django.utils import timezone
        from .models import Analysis

        archived = Analysis.objects.create(video=self.video, version="v1", finished_at=timezone.now(),
                                           published=True, model="Altmodell", payload={"prompt": "original"})
        url = f"{self.url}verlauf/{archived.pk}/entfernen/"
        self.assertContains(self.client.get(self.url), "Altmodell")
        self.assertNotContains(self.client.post(url, follow=True), "Altmodell")
        archived.refresh_from_db()
        self.assertTrue(archived.published)
        self.assertEqual(archived.payload, {"prompt": "original"})
        self.assertContains(self.client.get(f"/t/test/videos/{self.video.pk}/"), "Altmodell")

    def test_removing_dependent_jobs_only_clears_their_references(self):
        from django.utils import timezone
        from . import tasks
        from .models import Analysis

        saved = Analysis.objects.create(video=self.video, version="v1", published=True,
                                        payload={"chapters": ["stored"]}, finished_at=timezone.now())
        saved.transcript_job_id = tasks.transcribe_run.defer(tenant_id=str(self.tenant.pk), run_id=str(saved.pk))
        saved.save()
        self.video.sdr_job_id = tasks.sdr_copy.defer(
            tenant_id=str(self.tenant.pk), video_id=str(self.video.pk), version=self.video.version,
        )
        self.video.save()
        preview = self.client.post(self.clear)
        self.assertContains(preview, "Sprachtranskript")
        self.assertContains(preview, "SDR-Vorschau")
        self.client.post(self.clear, {"confirm": "yes", "through": preview.context["through"]})
        self.video.refresh_from_db()
        saved.refresh_from_db()
        self.assertIsNone(self.video.sdr_job_id)
        self.assertIsNone(saved.transcript_job_id)
        self.assertTrue(saved.published)
        self.assertEqual(saved.payload, {"chapters": ["stored"]})
