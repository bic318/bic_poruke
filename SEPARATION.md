# Donations, people and access: how they sit inside Poruke

In December 2026, donations, members, households and the donor portal were added to
this project as two **separate Django apps**:

| App | What it holds | URL |
|---|---|---|
| `pristup` | Users and access rights per module (Poruke, Donations, People) | `/korisnici/` |
| `donacije` | Funds, receipts, members, reports, tax statements, imports, households, people, life events, donor portal | `/donacije/`, `/ljudi/`, `/portal/` |
| `kalendar` | Community calendar: events, details, people assigned (from the records or just a typed name) | `/kalendar/` |

Poruke's own tables were **not changed**: no Poruke migration was added or edited.
Everything new lives in tables named `pristup_*` and `donacije_*`.

## Restore point

The last commit with Poruke only is tagged:

```
v1.0-poruke-prije-donacija   (= commit 66cde3c)
```

To look at it or deploy it again: `git checkout v1.0-poruke-prije-donacija`
(on Render: Manual Deploy → choose that commit). That code ignores the new tables,
so it runs fine against the same database.

**Before the first deploy of the donations code, take a database backup**
(Render → the Postgres database → Recovery → Export / or `pg_dump`). The new migrations only
*add* tables, but the backup makes the restore exact.

## Where Poruke was touched (all small, all on purpose)

| File | Change | Why |
|---|---|---|
| `config/settings.py` | `INSTALLED_APPS += pristup, donacije, kalendar`; middleware `pristup.middleware.ModuleAccessMiddleware`; context processors `pristup…access`, `donacije…badges` | turn the apps on |
| `config/urls.py` | `korisnici/` → `pristup.urls`; `""` → `donacije.urls` and `kalendar.urls` (before Poruke's) | the new pages |
| `poruke/hooks.py` (new) | `list_filters` + `visible_lists(user, qs)`; `background_jobs` + `run_background_jobs()` | lets another app hide lists, and run its own background work in the sender loop, without Poruke knowing about it |
| `poruke/management/commands/send_queue.py` | calls `hooks.run_background_jobs()` after each round | "Email all" tax statements are sent by the same background loop as texts |
| `poruke/permissions.py` | `sendable_lists()` passes through `visible_lists()` | private automatic lists |
| `poruke/views/lists.py` | list page and list detail pass through `visible_lists()` | same |
| `templates/base.html` | menu sections shown by access (`ACCESS.*`), `don.css` link, Calendar section (`kalendar/_nav.html`) | one menu for all modules |
| `templates/registration/login.html`, `poruke/static/poruke/app.css` | home page titled with `APP_NAME` ("BIC Portal"); Donor portal button (shown when `PORTAL_ON`, set by `donacije`) | one front door for texts, donors and staff |
| `config/settings.py` `APP_NAME` | default "BIC Portal" (was "BIC Poruke"); can still be set on Render | the site is more than messages |
| `bin/start.sh` | gunicorn `--timeout 300` (was 60) | big QuickBooks imports (all years) can take longer than a minute |
| `tools/translations.py` | also scans `pristup/`, `donacije/` and `kalendar/`, handles plurals | Bosnian texts |
| `locale/bs/…/django.po/.mo` | new Bosnian texts added | Bosnian texts |
| `config/settings.py` | `INSTALLED_APPS += sigurnost`; middleware `sigurnost.middleware.TwoFactorMiddleware`; context processor `sigurnost…warnings`; `AUTHENTICATION_BACKENDS = ["sigurnost.backends.LockoutBackend"]`; `SIGURNOST_REQUIRE_2FA` | security add-on: lockout, two-step sign-in, backup warning |
| `config/urls.py` | `sigurnost/` → `sigurnost.urls` | Security and backups page, two-step pages |
| `templates/base.html` | "Security and backups" menu item for administrators; red `SECURITY_WARN` line above the messages | backups not working must be visible |
| `templates/registration/login.html` | "locked for 15 minutes" message when `request.login_locked` | lockout |
| `requirements.txt` | `pyzipper`, `segno`, `requests` | encrypted ZIP, QR code, Google Drive |
| `config/urls.py` | `lists/` → Poruke's `lists_home` (last, so `{% url 'lists' %}` now gives `/lists/`); `login/` uses `next_page="/"` | `/` opens the donations Overview for users with donation access; the lists page moved to `/lists/` |
| `pristup/middleware.py`, `pristup/perms.py` | `/` → `/donacije/` for users with donation access; `home_url()` checks Donations first | Overview is everyone's first page (Messages-only users still land on the lists) |
| `templates/base.html` | Donations section above Messages; brand links to `/`; Messages "Settings" is now "Message settings" | menu order |
| `templates/poruke/settings.html` | title and heading "Message settings" | same name as in the menu |
| `poruke/tests.py` | the lists page is checked at `/lists/` instead of `/` | the address moved |

## Fundraising page (December 2026)

`/fundraising` (public) and Donation settings → Fundraising live inside the `donacije` app, in `donacije/fundraising/`. No Poruke file was changed for it. It adds three tables (`donacije_fundraisingcampaign`, `…fundraisingstart`, `…fundraisingdonor`; migration `donacije/0018_fundraising`) and never writes to donations: totals are read from the receipts on every page load. Text alerts run in the existing background loop (`poruke.hooks.background_jobs`, registered in `donacije/apps.py`).

Links from the new apps into Poruke's data (read-only for Poruke):

- `donacije.Person.contact` → `poruke.Contact` (the phone number's contact, `SET_NULL`).
- `donacije.AutoList.contact_list` → `poruke.ContactList`. An automatic list **is** a normal
  Poruke list; its members are written by `donacije/services/autolists.py`
  (source "Automatska lista / automatic list"). Poruke's consent rules still decide who gets texts.
- Receipts and sign-in codes go out through `poruke.services.sender.send_single`.
- A death recorded in People opts the phone out with `Contact.opt_out()`.

`sigurnost` (security) uses only `poruke.services.sender.send_single` (alert texts),
`poruke.services.phones` and `poruke.hooks.background_jobs` (the nightly backup). Removing it:
take it out of `INSTALLED_APPS`, the middleware, the context processor, `AUTHENTICATION_BACKENDS`
and `config/urls.py`; donations and users keep working (they check whether it is installed).

## Separating it again later

**A. Keep one database, two Render services (simplest).**
Deploy the same repo twice; in the Poruke service remove `donacije`/`pristup` from
`INSTALLED_APPS`/urls, in the Donations service keep them. Both share the database,
so the automatic lists keep working.

**B. Fully separate project.**
1. Copy `donacije/`, `pristup/` and `SEPARATION.md` into a new Django project.
2. Replace the four Poruke dependencies above: `poruke.Contact` / `ContactList` / `Membership`
   (automatic lists), `send_single` (texts), `poruke.services.phones` and `text.ascii_fold`
   (small helpers – copy them), and the `poruke_tags` `money`/`phone`/`get` filters.
3. Move the data: `python manage.py dumpdata donacije pristup auth.user --natural-foreign > out.json`,
   then `loaddata` in the new project. Set `Person.contact` to empty or map it to the new
   project's contacts.
4. In Poruke: revert the files in the table above (or `git checkout v1.0-poruke-prije-donacija --`
   for each of them), then drop the tables:
   `python manage.py migrate donacije zero && python manage.py migrate pristup zero`
   **before** removing the apps from `INSTALLED_APPS`. Automatic lists become ordinary lists.

## Access rights

- **Administrator** (`is_superuser`): everything, including *Users and access*.
- **Poruke administrator** (`is_staff`): Poruke settings, imports and all lists, as before.
- Everyone else gets only what is ticked on their user page:
  - Messages: *lists, contacts and sent* · *replies*
  - Donations: *record + daily + receipts* · *all donations, reports, members, tax statements* · *funds, signers, numbering, imports, voiding*
  - People: *households and contact details* · *family details (life events, work, household type)* · *approve portal updates*
- The first migration gives **every existing active user** both Poruke rights, so nobody
  loses access on deploy. List managers can still send to their own lists.

## Donor portal

`/portal/` – any living household member whose phone (or second phone) is on their record
signs in with a 6-digit code sent by text (10 minutes, 5 tries, 4 codes an hour per number,
session 30 days if "keep me signed in"). They see their household's donations, print receipts
and past years' tax statements, and send family news, a new address or contact details.
Nothing changes in the records until someone with *approve portal updates* approves it.
A reported death texts the number in *Donation settings → Receipts and rates* right away.
Turn the portal off there too.

## Calendar (`kalendar`)

Added later as its own app. It uses `donacije.Person` for people picked from the records
(the assignment can also be just a typed name and phone), and shows a person's events on the
person page through `kalendar/_person_events.html` (included only when the user has calendar access).
Access: `cal_view` (see) and `cal_edit` (add and change), ticked per user under Users and access.
To remove it: take `kalendar` out of `INSTALLED_APPS` and `config/urls.py`, and the two includes
(`base.html`, `donacije/person.html`).

