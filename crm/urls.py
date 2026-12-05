from django.urls import include, path
from django.views.generic import RedirectView

from .views import accounts, activities, campaigns, config, leads, reports

app_name = "crm"

urlpatterns = [
    # "My CRM" lives under its own path so the shell does not mark it active on
    # every CRM page (see FOUNDATION_REQUESTS 6).
    path("", RedirectView.as_view(pattern_name="crm:home"), name="index"),
    path("my/", reports.home, name="home"),
    # Leads and opportunities
    path("pipeline/", leads.pipeline, name="pipeline"),
    path("pipeline/add/", leads.pipeline_add, name="pipeline_add"),
    path("leads/", leads.lead_list, name="leads"),
    path("opportunities/", leads.opportunity_list, name="opportunities"),
    path("leads/new/", leads.lead_edit, name="lead_new"),
    path("leads/import/", leads.lead_import, name="lead_import"),
    path("leads/merge/", leads.lead_merge, name="merge"),
    path("leads/assign-all/", leads.assign_all, name="assign_all"),
    path("leads/<int:pk>/", leads.lead_detail, name="lead_detail"),
    path("leads/<int:pk>/edit/", leads.lead_edit, name="lead_edit"),
    path("leads/<int:pk>/products/", leads.lead_products, name="lead_products"),
    path("leads/<int:pk>/stage/", leads.lead_stage, name="lead_stage"),
    path("leads/<int:pk>/won/", leads.lead_won, name="lead_won"),
    path("leads/<int:pk>/lost/", leads.lead_lost, name="lead_lost"),
    path("leads/<int:pk>/restore/", leads.lead_restore, name="lead_restore"),
    path("leads/<int:pk>/probability/", leads.lead_probability, name="lead_probability"),
    path("leads/<int:pk>/convert/", leads.lead_convert, name="lead_convert"),
    path("leads/<int:pk>/merge/", leads.lead_merge, name="lead_merge"),
    path("leads/<int:pk>/assign/", leads.lead_assign, name="lead_assign"),
    path("leads/<int:pk>/plan/", leads.lead_plan, name="lead_plan"),
    path("leads/<int:pk>/quotation/", leads.lead_quotation, name="lead_quotation"),
    # Accounts
    path("accounts/", accounts.account_list, name="accounts"),
    path("accounts/new/", accounts.account_new, name="account_new"),
    path("accounts/<int:pk>/", accounts.account_detail, name="account_detail"),
    path("accounts/<int:pk>/edit/", accounts.account_edit, name="account_edit"),
    path("accounts/<int:pk>/plan/", accounts.account_plan, name="account_plan"),
    path("accounts/<int:account_pk>/people/new/", accounts.person_edit, name="person_new"),
    path("accounts/<int:account_pk>/people/<int:pk>/", accounts.person_edit,
         name="person_edit"),
    # Activities, calendar, routes
    path("activities/", activities.activity_list, name="activities"),
    path("activities/new/", activities.activity_edit, name="activity_new"),
    path("activities/<int:pk>/", activities.activity_edit, name="activity_edit"),
    path("activities/<int:pk>/done/", activities.activity_done, name="activity_done"),
    path("log/", activities.quick_log, name="quick_log"),
    path("activities/<int:pk>/checkin/", activities.stop_checkin, name="checkin"),
    path("calendar/", activities.calendar_view, name="calendar"),
    path("routes/", activities.route_list, name="routes"),
    path("routes/new/", activities.route_new, name="route_new"),
    path("routes/<int:pk>/", activities.route_detail, name="route_detail"),
    path("routes/<int:pk>/action/", activities.route_action, name="route_action"),
    # Campaigns and segments
    path("campaigns/", campaigns.campaign_list, name="campaigns"),
    path("campaigns/new/", campaigns.campaign_edit, name="campaign_new"),
    path("campaigns/<int:pk>/", campaigns.campaign_detail, name="campaign_detail"),
    path("campaigns/<int:pk>/edit/", campaigns.campaign_edit, name="campaign_edit"),
    path("campaigns/<int:pk>/build/", campaigns.campaign_build, name="campaign_build"),
    path("campaigns/<int:pk>/targets/", campaigns.campaign_targets, name="campaign_targets"),
    path("segments/", campaigns.segment_list, name="segments"),
    path("segments/new/", campaigns.segment_edit, name="segment_new"),
    path("segments/<int:pk>/", campaigns.segment_detail, name="segment_detail"),
    path("segments/<int:pk>/edit/", campaigns.segment_edit, name="segment_edit"),
    # Teams
    path("teams/", config.teams, name="teams"),
    path("teams/new/", config.team_edit, name="team_new"),
    path("teams/<int:pk>/", config.team_detail, name="team_detail"),
    path("teams/<int:pk>/edit/", config.team_edit, name="team_edit"),
    path("teams/<int:pk>/copy-stages/", config.copy_stages, name="team_copy_stages"),
    path("teams/<int:team_pk>/members/new/", config.member_edit, name="member_new"),
    path("teams/<int:team_pk>/members/<int:pk>/", config.member_edit, name="member_edit"),
    # Reports
    path("reports/", reports.report_hub, name="reports"),
    path("reports/<slug:key>/", reports.report, name="report"),
    path("briefing/", reports.briefing, name="briefing"),
    # Settings
    path("settings/", config.settings_hub, name="settings"),
    path("settings/product-lines/", include(config.product_lines.urls("product_lines"))),
    path("settings/stages/", include(config.stages.urls("stages"))),
    path("settings/targets/", include(config.targets.urls("targets"))),
    path("settings/assignment/", include(config.assignment_rules.urls("assignment_rules"))),
    path("settings/scoring/", include(config.scoring_rules.urls("scoring_rules"))),
    path("settings/scoring/rescore/", config.rescore_all, name="rescore"),
    path("settings/activity-types/", include(config.activity_types.urls("activity_types"))),
    path("settings/plans/", config.plans, name="plans"),
    path("settings/plans/new/", config.plan_edit, name="plan_new"),
    path("settings/plans/<int:pk>/", config.plan_edit, name="plan_edit"),
]
