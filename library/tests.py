from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from .management.commands.import_legacy import legacy_path
from .media import file_version
from .models import Collection, Membership, Tenant, Video
from .omni import chapters
from .views import byte_range


class MediaContractTests(SimpleTestCase):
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
