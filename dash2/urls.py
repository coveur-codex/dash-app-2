from django.contrib.auth.views import LoginView, LogoutView
from django.http import HttpResponse
from django.urls import path

from library import setup_views, uploads, views

urlpatterns = [
    path("healthz/", lambda request: HttpResponse("ok"), name="health"),
    path("anmelden/", LoginView.as_view(), name="login"),
    path("abmelden/", LogoutView.as_view(), name="logout"),
    path("verwaltung/", setup_views.setup, name="setup"),
    path("", views.home, name="home"),
    path("t/<slug:tenant>/", views.library, name="library"),
    path("t/<slug:tenant>/szenen/", views.scene_search, name="scenes"),
    path("t/<slug:tenant>/auftraege/", views.job_list, name="jobs"),
    path("t/<slug:tenant>/auftraege/<int:job_id>/loeschen/", views.remove_job, name="remove-job"),
    path("t/<slug:tenant>/auftraege/leeren/", views.clear_jobs, name="clear-jobs"),
    path("t/<slug:tenant>/auftraege/verlauf/<uuid:run_id>/entfernen/", views.hide_job, name="hide-job"),
    path("t/<slug:tenant>/bestaende/<uuid:collection_id>/import/", views.start_scan, name="scan"),
    path("t/<slug:tenant>/videos/upload/", uploads.upload, name="upload"),
    path("t/<slug:tenant>/videos/analyse/", views.bulk_analysis, name="bulk"),
    path("t/<slug:tenant>/videos/<uuid:video_id>/", views.video_detail, name="video"),
    path("t/<slug:tenant>/videos/<uuid:video_id>/analyse/<uuid:run_id>/transkript/",
         views.start_transcript, name="start-transcript"),
    path("t/<slug:tenant>/videos/<uuid:video_id>/analyse/<uuid:run_id>/aktiv/",
         views.activate_analysis, name="activate-analysis"),
    path("t/<slug:tenant>/videos/<uuid:video_id>/analyse/", views.start_analysis, name="analyze"),
    path("t/<slug:tenant>/videos/<uuid:video_id>/bewertung/", views.rate, name="rate"),
    path("t/<slug:tenant>/videos/<uuid:video_id>/sdr/", views.start_sdr, name="start-sdr"),
    path("t/<slug:tenant>/videos/<uuid:video_id>/datei/", views.stream, name="stream"),
    path("t/<slug:tenant>/videos/<uuid:video_id>/poster/<slug:version>/", views.poster, name="poster"),
    path("t/<slug:tenant>/szenen/<int:chapter_id>/vorschau/", views.scene_preview, name="scene-preview"),
]
