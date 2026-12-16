from django.urls import path

from . import item_views, room, views

urlpatterns = [
    path("", views.meetings, name="landing"),
    path("new/", views.meeting_new, name="meeting_new"),
    path("<int:pk>/", views.meeting, name="meeting"),
    path("<int:pk>/edit/", views.meeting_edit, name="meeting_edit"),
    path("<int:pk>/agenda/", views.agenda_save, name="agenda_save"),
    path("<int:pk>/agenda/<int:item_pk>/attach/", views.agenda_attach, name="agenda_attach"),
    path("<int:pk>/attendees/add/", views.attendee_add, name="attendee_add"),
    path("<int:pk>/attendees/<int:att_pk>/", views.attendee_change, name="attendee_change"),
    path("<int:pk>/finalise/", views.meeting_submit, name="meeting_submit"),
    path("<int:pk>/approve/", views.meeting_approve, name="meeting_approve"),
    path("<int:pk>/send-back/", views.meeting_send_back, name="meeting_send_back"),
    path("<int:pk>/send-update/", views.meeting_send_update, name="meeting_send_update"),
    path("<int:pk>/cancel/", views.meeting_cancel, name="meeting_cancel"),
    path("<int:pk>/calendar/", views.calendar_retry, name="calendar_retry"),
    path("<int:pk>/respond/", views.respond, name="respond"),
    path("<int:pk>/table/", views.table, name="table"),
    path("<int:pk>/tabled/<int:point_pk>/", views.tabled_decide, name="tabled_decide"),
    path("<int:pk>/versions/<int:number>/", views.version, name="version"),
    path("<int:pk>/room/", room.room, name="room"),
    path("<int:pk>/room/act/", room.room_act, name="room_act"),
    path("<int:pk>/room/state/", room.room_state, name="room_state"),
    path("items/", item_views.items, name="items"),
    path("items/<int:pk>/", item_views.item, name="item"),
]
