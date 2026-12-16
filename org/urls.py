from django.urls import path

from core import licence

from . import views

urlpatterns = [
    path("admin/", views.admin_home, name="admin_home"),
    path("admin/organisation/", views.org_tree, name="org_tree"),
    path("admin/organisation/add-company/", views.company_add, name="company_add"),
    path("admin/organisation/<int:pk>/", views.org_node, name="org_node"),
    path("admin/organisation/<int:pk>/add/", views.child_add, name="org_child_add"),
    path("admin/people/", views.people, name="people"),
    path("admin/people/invite/", views.person_invite, name="person_invite"),
    path("admin/people/external/", views.external_add, name="external_add"),
    path("admin/people/<int:pk>/", views.person_edit, name="person_edit"),
    path("admin/people/<int:pk>/invite-again/", views.person_reinvite, name="person_reinvite"),
    path("admin/people/<int:pk>/roles/add/", views.role_add, name="role_add"),
    path("admin/people/<int:pk>/roles/<int:role_pk>/remove/", views.role_remove, name="role_remove"),
    path("admin/groups/add/", views.group_edit, name="group_add"),
    path("admin/groups/<int:pk>/", views.group_edit, name="group_edit"),
    path("admin/impact-matrix/", views.matrix, name="matrix"),
    path("admin/rules/", views.rules, name="rules"),
    path("admin/security/", views.security, name="security"),
    path("admin/licence/", licence.subscription_page, name="subscription"),
    path("invite/<str:token>/", views.invite_accept, name="invite_accept"),
]
