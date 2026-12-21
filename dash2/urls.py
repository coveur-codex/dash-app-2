from django.contrib.auth.views import LoginView, LogoutView
from django.http import HttpResponse
from django.urls import path

from library import views

urlpatterns = [
    path("healthz/", lambda request: HttpResponse("ok"), name="health"),
    path("anmelden/", LoginView.as_view(), name="login"),
    path("abmelden/", LogoutView.as_view(), name="logout"),
    path("", views.home, name="home"),
    path("t/<slug:tenant>/", views.library, name="library"),
    path("t/<slug:tenant>/szenen/", views.scene_search, name="scenes"),
    path("t/<slug:tenant>/auftraege/", views.job_list, name="jobs"),
    path("t/<slug:tenant>/bestaende/<uuid:collection_id>/import/", views.start_scan, name="scan"),
    path("t/<slug:tenant>/videos/analyse/", views.bulk_analysis, name="bulk"),
    path("t/<slug:tenant>/videos/<uuid:video_id>/", views.video_detail, name="video"),
    path("t/<slug:tenant>/videos/<uuid:video_id>/analyse/", views.start_analysis, name="analyze"),
    path("t/<slug:tenant>/videos/<uuid:video_id>/bewertung/", views.rate, name="rate"),
    path("t/<slug:tenant>/videos/<uuid:video_id>/datei/", views.stream, name="stream"),
    path("t/<slug:tenant>/videos/<uuid:video_id>/poster/<slug:version>/", views.poster, name="poster"),
    path("t/<slug:tenant>/szenen/<int:chapter_id>/vorschau/", views.scene_preview, name="scene-preview"),
]
