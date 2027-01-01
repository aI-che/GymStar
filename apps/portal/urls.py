from django.urls import path

from . import (
    desk,
    exercise_library,
    exercise_picker,
    manage,
    member,
    member_activity,
    trainer,
    views,
)

urlpatterns = [
    path("", views.home, name="home"),
    path("staff/", views.staff_home, name="staff_home"),
    path("staff/api/overview/", views.staff_overview_data, name="staff_overview_data"),
    path("trainer/", views.trainer_home, name="trainer_home"),
    path("member/", views.member_home, name="member_home"),
    path("register/", member.register, name="register"),
    path("member/membership/", member.membership, name="member_membership"),
    path("member/membership/<int:subscription_id>/freeze/", member.freeze, name="member_freeze"),
    path(
        "member/membership/<int:subscription_id>/unfreeze/", member.unfreeze, name="member_unfreeze"
    ),
    path("member/membership/renew/", member.renew, name="member_renew"),
    path("member/profile/", member.profile, name="member_profile"),
    path("member/classes/", member_activity.classes, name="member_classes"),
    path("member/classes/<int:schedule_id>/book/", member_activity.book, name="member_book"),
    path("member/classes/<int:schedule_id>/cancel/", member_activity.cancel, name="member_cancel"),
    path("member/workouts/", member_activity.workouts, name="member_workouts"),
    path("trainer/classes/", trainer.classes, name="trainer_classes"),
    path("trainer/classes/<int:schedule_id>/", trainer.class_detail, name="trainer_class"),
    path(
        "trainer/classes/<int:schedule_id>/members/<int:member_id>/attendance/",
        trainer.mark,
        name="trainer_mark",
    ),
    path("trainer/members/", trainer.members, name="trainer_members"),
    path("trainer/members/<int:member_id>/", trainer.member_detail, name="trainer_member"),
    path(
        "trainer/members/<int:member_id>/pt-session/", trainer.pt_session, name="trainer_pt_session"
    ),
    path("trainer/logs/<int:log_id>/feedback/", trainer.feedback, name="trainer_feedback"),
    path("trainer/programs/", trainer.programs, name="trainer_programs"),
    path("trainer/programs/new/", trainer.program_new, name="trainer_program_new"),
    path("staff/members/", desk.members, name="staff_members"),
    path("staff/api/members/", desk.members_data, name="staff_members_data"),
    path("staff/members/new/", desk.member_new, name="staff_member_new"),
    path("staff/members/<int:member_id>/", desk.member_detail, name="staff_member"),
    path("staff/members/<int:member_id>/renew/", desk.renew, name="staff_renew"),
    path("staff/members/<int:member_id>/pt-package/", desk.pt_package, name="staff_pt_package"),
    path("staff/subscriptions/<int:subscription_id>/freeze/", desk.freeze, name="staff_freeze"),
    path(
        "staff/subscriptions/<int:subscription_id>/unfreeze/", desk.unfreeze, name="staff_unfreeze"
    ),
    path("staff/checkin/", desk.checkin, name="staff_checkin"),
    path("staff/plans/", manage.plans, name="staff_plans"),
    path("staff/plans/new/", manage.plan_new, name="staff_plan_new"),
    path("staff/plans/<int:plan_id>/", manage.plan_edit, name="staff_plan"),
    path("staff/rooms/", manage.rooms, name="staff_rooms"),
    path("staff/rooms/new/", manage.room_new, name="staff_room_new"),
    path("staff/rooms/<int:room_id>/", manage.room_edit, name="staff_room"),
    path("staff/classes/", manage.classes, name="staff_classes"),
    path("staff/classes/new/", manage.class_new, name="staff_class_new"),
    path("staff/classes/<int:schedule_id>/cancel/", manage.class_cancel, name="staff_class_cancel"),
    path("exercises/suggest/", exercise_picker.exercise_suggest, name="exercise_suggest"),
    path("staff/exercises/", exercise_library.exercises, name="staff_exercises"),
    path("staff/exercises/new/", exercise_library.exercise_new, name="staff_exercise_new"),
    path(
        "staff/exercises/<int:exercise_id>/",
        exercise_library.exercise_detail,
        name="staff_exercise",
    ),
    path(
        "staff/exercises/<int:exercise_id>/edit/",
        exercise_library.exercise_edit,
        name="staff_exercise_edit",
    ),
    path(
        "staff/exercises/<int:exercise_id>/delete/",
        exercise_library.exercise_delete,
        name="staff_exercise_delete",
    ),
    path("staff/announcements/", manage.announcements, name="staff_announcements"),
    path(
        "staff/announcements/<int:announcement_id>/delete/",
        manage.announcement_delete,
        name="staff_announcement_delete",
    ),
    path("staff/revenue/", manage.revenue, name="staff_revenue"),
]
