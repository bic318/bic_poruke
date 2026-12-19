from django.urls import path, re_path, register_converter
from django.views.generic import RedirectView

from .fundraising import views as fr
from .views import admin, donations as don, people as ppl, portal, reports as rep


class ReceiptConverter:
    """'19460' or 'A-1234' (QuickBooks invoices before 2017)."""
    regex = r"[A-Za-z]{0,4}-?[0-9]+"

    def to_python(self, value):
        return value

    def to_url(self, value):
        return str(value)


register_converter(ReceiptConverter, "rno")

urlpatterns = [
    # Donations (staff)
    path("donacije/", don.overview, name="don_home"),
    path("donacije/nova/", don.new, name="don_new"),
    path("donacije/sve/", don.all_donations, name="don_all"),
    path("donacije/obrisane/", don.deleted, name="don_deleted"),
    path("donacije/obrisane/<int:pk>/vrati/", don.restore, name="don_restore"),
    path("donacije/dnevno/", don.daily, name="don_daily"),
    path("donacije/dnevno/<str:day>/", don.daily, name="don_daily_day"),
    path("donacije/clanovi/", don.members, name="don_members"),
    path("donacije/lista/<str:rule>/poruka/", don.list_message, name="don_list_message"),
    path("donacije/izvjestaji/", rep.reports, name="don_reports"),
    path("donacije/porezne/", rep.statements, name="don_tax"),
    path("donacije/porezne/stampa/", rep.statement_print, name="don_tax_print_all"),
    path("donacije/porezne/poslano/", rep.statement_mark, name="don_tax_mark"),
    path("donacije/porezne/posalji-sve/", rep.statements_email_all, name="don_tax_email_all"),
    path("donacije/porezne/test-email/", rep.email_test, name="don_email_test"),
    path("donacije/porezne/email-provjera/", rep.email_check, name="don_email_check"),
    path("donacije/porezne/slanje/<int:pk>/", rep.statements_batch, name="don_tax_batch"),
    path("donacije/porezne/<int:hid>/", rep.statement_print, name="don_tax_print"),
    path("donacije/porezne/<int:hid>/email/", rep.statement_email, name="don_tax_email"),
    path("donacije/uvoz/", admin.import_upload, name="don_import"),
    path("donacije/uvoz/<int:pk>/", admin.import_map, name="don_import_map"),
    path("donacije/uvoz/<int:pk>/pregled.xlsx", admin.import_review_xlsx, name="don_import_review"),
    path("donacije/uvoz/<int:pk>/ponisti/", admin.import_undo, name="don_import_undo"),
    path("donacije/postavke/", admin.settings_view, name="don_settings"),
    path("donacije/postavke/liste/akcija/", admin.autolist_action, name="don_autolist_action"),
    path("donacije/postavke/potpisnik/novi/", admin.signer_edit, name="don_signer_new"),
    path("donacije/postavke/potpisnik/<int:pk>/", admin.signer_edit, name="don_signer_edit"),
    path("donacije/postavke/fond/novi/", admin.fund_edit, name="don_fund_new"),
    path("donacije/postavke/fond/<int:pk>/", admin.fund_edit, name="don_fund_edit"),
    path("donacije/postavke/fundraising/", fr.settings_tab, name="fundraising_settings"),
    path("donacije/postavke/fundraising/izvoz.<str:fmt>", fr.export, name="fundraising_export"),
    path("donacije/postavke/<str:tab>/", admin.settings_view, name="don_settings_tab"),
    path("donacije/api/donori/", don.donor_search, name="don_api_donors"),
    path("donacije/api/kontakt/<int:hid>/", don.donor_contact, name="don_api_contact"),
    path("donacije/<rno:number>/", don.detail, name="don_detail"),
    path("donacije/<rno:number>/uplatnica/", don.receipt, name="don_receipt"),
    path("donacije/<rno:number>/uredi/", don.edit, name="don_edit"),
    path("donacije/<rno:number>/ponisti/", don.void, name="don_void"),
    path("donacije/<rno:number>/obrisi/", don.delete, name="don_delete"),
    path("donacije/<rno:number>/sms/", don.sms, name="don_sms"),
    path("donacije/<rno:number>/email/", don.email_receipt, name="don_receipt_send"),
    # People (staff)
    path("ljudi/", ppl.people_home, name="ppl"),
    path("ljudi/novo/", ppl.household_edit, name="ppl_household_new"),
    path("ljudi/povezi/", ppl.link_contacts, name="ppl_link"),
    path("ljudi/spoji/", ppl.merge_households, name="ppl_merge"),
    path("ljudi/postavke/", ppl.people_settings, name="ppl_settings"),
    path("ljudi/zahtjevi/", ppl.review, name="ppl_review"),
    path("ljudi/zahtjevi/<int:pk>/", ppl.review_action, name="ppl_review_action"),
    path("ljudi/api/osobe/", ppl.person_search, name="ppl_api_people"),
    path("ljudi/d/<int:pk>/", ppl.household_detail, name="ppl_household"),
    path("ljudi/d/<int:pk>/uredi/", ppl.household_edit, name="ppl_household_edit"),
    path("ljudi/d/<int:pk>/zakljucaj/", ppl.household_lock, name="ppl_household_lock"),
    path("ljudi/o/<int:pk>/zakljucaj/", ppl.person_lock, name="ppl_person_lock"),
    path("ljudi/d/<int:pk>/clan/", ppl.member_add, name="ppl_member_add"),
    path("ljudi/clan/<int:pk>/uloga/", ppl.member_role, name="ppl_member_role"),
    path("ljudi/o/<int:pk>/", ppl.person_detail, name="ppl_person"),
    path("ljudi/o/<int:pk>/uredi/", ppl.person_edit, name="ppl_person_edit"),
    path("ljudi/o/<int:pk>/spoji/", ppl.person_merge, name="ppl_person_merge"),
    path("ljudi/o/<int:pk>/dogadjaj/", ppl.life_event, name="ppl_event"),
    path("ljudi/dogadjaj/<int:pk>/obrisi/", ppl.event_delete, name="ppl_event_delete"),
    # Fundraising page (public, no sign-in): settings are in Donation settings → Fundraising
    path("fundraising/", fr.public, name="fundraising"),
    path("fundraising/live/", fr.live, name="fundraising_live"),
    # Donor portal (public): last name + phone -> code by text. Lives at /donor/ (e.g. portal.bicstl.com/donor/).
    path("donor/", portal.start, name="portal"),
    path("donor/kod/", portal.code, name="portal_code"),
    path("donor/odjava/", portal.sign_out, name="portal_signout"),
    path("donor/uplate/", portal.donations, name="portal_donations"),
    path("donor/uplatnica/<rno:number>/", portal.receipt, name="portal_receipt"),
    path("donor/porezna/<int:year>/", portal.statement, name="portal_statement"),
    path("donor/porodica/", portal.family, name="portal_family"),
    path("donor/podaci/", portal.details, name="portal_details"),
    # old addresses keep working
    re_path(r"^portal/(?P<rest>.*)$", RedirectView.as_view(url="/donor/%(rest)s", query_string=True)),
]
