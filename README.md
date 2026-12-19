# BIC Poruke – community messaging

Text any uploaded list (Announcements, Janaza notices, Members, Sisters, Youth, Volunteers, Board…)
through Twilio, replacing Textedly. Built on the same pattern as BIC Mekteb: Django on Render,
Twilio Messaging Service, `/twilio/odgovor/` and `/twilio/status/` webhooks, and a `console`
simulation mode.

## What it does

| Screen | What you can do |
|---|---|
| **Lists** | Lists with join keywords, counts, last message, T-Mobile daily usage |
| **Contacts** | Search by last name (Begic finds Begić) or phone; sort by last name or phone; click a contact to see name, number, opt-in/opt-out status, every list they're on (add/remove) and recent texts |
| **New message** | Pick lists (and lists to leave out), templates, `{ime}` `{org}` `{lista}`, optional picture. Live **1 SMS / 2 SMS / 3 SMS** counter. "Reply STOP to opt out." is always added once. Short links (bit.ly, forms.gle…) are blocked |
| **Preview** | Exact recipients after duplicates, opt-outs, invalid numbers and missing consent; SMS per person, total SMS, cost, daily limit; test send to your phone |
| **Sent** | Delivery status per person, Twilio error codes, cancel what's still waiting, CSV export |
| **Replies** | Conversations by phone number, reply from the app, STOP/START/keyword notes |
| **Import contacts** | CSV/Excel (Textedly export): match columns, check results, import |
| **Settings** | STOP line, quiet hours, daily limit and Mekteb reserve, prices, blocked link domains |
| Public pages | `/join/` sign-up form, `/terms/` SMS terms, `/privacy/` – needed for the A2P campaign |

Rules built in:
- STOP (or UNSUBSCRIBE, CANCEL…) opts the person out of **every** list. Only they can opt back in by texting START.
- Texting a list keyword (e.g. `VOLONTER`) joins that list, records consent and sends the welcome text.
- Opted-out people stay opted out on import.
- Nobody without an opt-in source gets texts.
- Sending pauses outside quiet hours (8 AM–9 PM Central by default) unless the list or message is urgent.
- The sender stops for the day before the T-Mobile limit, keeping a reserve for Mekteb (same EIN).
- č ć š ž đ are sent as c c s z dj, so a Bosnian SMS keeps 160 characters.
- Pictures are resized to about 600 KB and stored in Postgres (Render's disk is wiped on deploy).

## Donations, members and people (added December 2026)

Two add-on apps live in this project. See **[SEPARATION.md](SEPARATION.md)** for exactly what
was touched, the restore point (`v1.0-poruke-prije-donacija`) and how to split them out again.

| Screen | What you can do |
|---|---|
| **Donations → Overview** | Today, month, year, members paid, not renewed, totals by fund, automatic lists |
| **New donation** | Find the donor by name, last 4 phone digits, email or H-code; one receipt with several funds; check #, non-cash donations, goods received (IRS quid pro quo); saved immediately with the next receipt number (never reused); print (1 or 2 copies per page), email or text the receipt |
| **Today's donations** | Daily list, totals by payment method and fund, cash and check count with difference |
| **All donations** | Search and filter, edit, void (crossed out, number stays used) |
| **Members** | Who paid membership per year, who hasn't renewed, expected rate (family $400, single $200, retirees/students $100) |
| **Reports** | By fund (with sub-funds), date, donor, payment method, detailed list, lapsed donors; Excel download, print |
| **Tax statements** | Any past year (and the current year so far), one or all, signer, mark as sent, email |
| **Import** | QuickBooks *Sales by Item Detail* (items → funds, invoice # → receipt #, memo → payment method), QuickBooks *Customer Contact List* or any Excel/CSV; preview before saving |
| **Donation settings** | Organization, logo, seal, signers with signature pictures, funds and sub-funds, receipt wording, numbering, rates, automatic Poruke lists |
| **People → Households** | Households with type (incl. single parent), people, roles, phones, SMS consent, giving and membership by year |
| **Person** | Family tree (parents, spouse, siblings, children, grandchildren across households), life events, education and work |
| **Life event** | Birth, nikah, college, graduation, new job, retirement, moves out, divorce, death, moved away, milestone – shows what will happen before saving |
| **Portal updates** | Family news, addresses and details sent from the donor portal, approve or decline |
| **Users and access** | Administrator creates users and ticks the modules and parts each one may use |
| **Donor portal** `/portal/` | Household members sign in with a code texted to their phone: donations, receipts, tax statements, family news, address, SMS on/off |

`python manage.py donacije_sync` refreshes the automatic lists and links people to Poruke contacts
by phone (they also update after every donation and life event).

## Languages: Bosanski / English

The app starts in **Bosnian** for everyone (like BIC Mekteb). The **Bosanski / English**
buttons on the home page, in the side menu and on the public pages switch the language; the
choice is remembered for a year in that browser.

- Translations live in `locale/bs/LC_MESSAGES/django.po` (English text → Bosnian `msgstr`).
- After changing texts: `pip install polib` then `python tools/translations.py --write`
  (lists anything untranslated and compiles the `.mo` file Django reads). Commit both files.
- Text messages themselves are not translated: what you type is what is sent. The STOP line is
  set under **Settings → STOP line** (e.g. “Reply STOP to opt out.” or “Odgovorite STOP za odjavu.”).

## Logo

`poruke/static/poruke/logo.png` (the IZ logo) is used on the home page, in the side menu and on
public pages; `favicon.png` is the browser tab icon. Replace the files to change them.

## Run it on your Mac

```bash
cd bic_poruke
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # SMS_BACKEND=console: nothing is really sent
python manage.py migrate
python manage.py createsuperuser
python manage.py seed_demo      # optional: sample lists and contacts
python manage.py runserver
```

Open http://localhost:8000: the home page is the sign-in page. In simulation mode (`DEBUG=1`), sends are processed
right away and the texts are printed in the terminal.

**VS Code:** File → Open Folder → `bic_poruke`. Choose the `.venv` interpreter when asked.
The Run and Debug panel has **Run server**, **Sender loop**, **Server + sender** and **Run tests**.

Tests: `python manage.py test poruke`

## Deploy on Render (same workspace as Mekteb)

1. Create a new GitHub repository (e.g. `bic318/bic_poruke`) and push this folder:
   ```bash
   git init && git add . && git commit -m "BIC Poruke"
   git remote add origin https://github.com/bic318/bic_poruke.git
   git push -u origin main
   ```
2. Render → **New → Blueprint** → pick the repository. `render.yaml` creates:
   - `bic-poruke` web service (Starter, $7/mo) – also runs the sender loop
   - `bic-poruke-db` Postgres (Basic 256 MB, $6/mo)
3. When asked, fill in the `sync: false` variables:
   - `SMS_BACKEND` = `console` for now (switch to `twilio` after the campaign is approved)
   - `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN` – same as Mekteb (or share them via an Environment Group)
   - `TWILIO_MESSAGING_SERVICE_SID` – the **new** BIC Community service (`MG…`)
   - `ORG_CONTACT_EMAIL`, `ORG_CONTACT_PHONE` – shown on the terms and privacy pages
4. Settings → **Custom Domains** → add `poruke.bicstl.com`, then add the CNAME at your DNS
   (Cloudflare: DNS only / grey cloud until verified). This uses your 2nd free domain.
5. Service → **Shell**: `python manage.py createsuperuser`
6. Users: in `/admin/` add users. *Staff status* = admin. A non-staff user who is a
   **manager** on a list can send to that list only. Anyone else can only view.

If sends get large or slow, uncomment the worker in `render.yaml` (+$7/mo) and set
`SENDER_IN_WEB=0` on the web service.

## Twilio setup

1. **Messaging → Services → Create** “BIC Community”. Buy a new 314 number with SMS + MMS
   and add it to the sender pool.
2. **Incoming messages → Send a webhook**: `https://poruke.bicstl.com/twilio/odgovor/` (HTTP POST).
   Delivery status is sent automatically with each text (`/twilio/status/`).
3. **Opt-out**: keep Twilio's default STOP/START/HELP handling. Set the HELP reply, e.g.
   “BIC community texts. Info: admin@bicstl.com. Msg frequency varies. Msg & data rates may apply. Reply STOP to opt out.”
4. Keep **MMS Converter** on (default), so phones without MMS get a link to the picture.
5. **Regulatory Compliance → new A2P campaign** on the existing BIC brand, linked to BIC Community:
   - Use case: Mixed (or Low Volume Mixed if under 2,000 texts a day to T-Mobile)
   - Description: community announcements, events, prayer and janaza notices, programs and
     volunteer requests from Bosnian Islamic Center to people who opted in
   - Opt-in: texting a list keyword to the number, the sign-up form at
     `https://poruke.bicstl.com/join/` (checkbox), or written/in-person consent; existing
     Textedly subscribers who opted in there
   - Privacy: `https://poruke.bicstl.com/privacy/` · Terms: `https://poruke.bicstl.com/terms/`
   - Embedded links: **yes**. Embedded phone numbers: only if you'll use them
   - Sample messages (one with a link, one with a picture):
     - “Selam Amina! BIC needs volunteers for Community Iftar on Sat, Mar 7. Sign up: https://docs.google.com/forms/d/e/…/viewform Reply STOP to opt out.”
     - “BIC: Janaza namaz for [name] will be held today after Dhuhr at the masjid. Reply STOP to opt out.” (with flyer picture)
6. When the campaign shows **Verified**, set `SMS_BACKEND=twilio` on Render and send a test to yourself
   from the Preview screen.

T-Mobile's daily limit is shared by every campaign under BIC's EIN, including Mekteb.
Check the limit in Trust Hub and set it under **Settings → Daily limit**.

## Email (tax statements as PDF)

Tax statements can be downloaded as a PDF (same layout as the printed one) and, once email is
set up, sent from **Donacije → Porezne potvrde → Pošalji PDF** as an attachment. Set these on the
Render service (Environment), then redeploy:

| Key | Google Workspace example |
|---|---|
| `EMAIL_HOST` | `smtp.gmail.com` |
| `EMAIL_PORT` | `587` |
| `EMAIL_HOST_USER` | `admin@bicstl.com` (the mailbox that sends) |
| `EMAIL_HOST_PASSWORD` | an **app password** for that mailbox (Google Account → Security → App passwords; needs 2-step verification) |
| `DEFAULT_FROM_EMAIL` | `Bosnian Islamic Center <admin@bicstl.com>` |

Microsoft 365 uses `smtp.office365.com` / 587. SendGrid, Postmark, Resend and similar services
also work through SMTP. Replies go to the organization email from Donacije → Postavke.
Without `EMAIL_HOST` the Email button opens your email program with the statement as text.

**Send test email** (on the tax statements page) shows which server and port the site used, or
what went wrong. If the server hangs up on the configured port, the site also tries 587 (STARTTLS)
and 465 (SSL) and keeps the one that works.

**Email all** queues one email per household that gave in the year and has an email address
(households that already got theirs by email are skipped unless you tick "send again"). The
background sender loop (`bin/start.sh`) sends about `EMAIL_RATE_PER_MINUTE` a minute (default 30),
so ~800 statements take about half an hour; you can close the page, watch progress, or press Stop.

## Security and backups (`sigurnost`, added December 2026)

Administration → **Security and backups** (administrators only).

**Nightly backup to Google Drive.** Every night after 2:00 (Chicago time) the site exports every
table, packs it in a ZIP locked with `BACKUP_PASSPHRASE` (AES-256) and uploads it to the Drive
folder "BIC Portal – backups". It keeps the newest backup of each of the last 7 days, 4 weeks
and 12 months; older ones go to the Drive trash. A failed backup is retried (up to 3 times that
night), texted to the alert phones, and shown as a red line on every page for administrators.
"Download a backup to this computer" gives the same file without Drive.

Set up once:

1. Render → service → Environment: add `BACKUP_PASSPHRASE` (a long sentence, 12+ characters).
   Keep a copy in a safe place – without it no backup can be opened.
2. Google Cloud (console.cloud.google.com), signed in as the Workspace account that should own
   the backups (e.g. admin@bicstl.com):
   - Create a project "BIC Portal".
   - APIs & Services → Library → **Google Drive API** → Enable.
   - OAuth consent screen → User type **Internal** → app name "BIC Portal", your email → Save.
     (A Gmail account must choose External and press **Publish app**, otherwise the permission
     stops working after 7 days.)
   - Credentials → Create credentials → **OAuth client ID** → Web application →
     Authorized redirect URI: the address shown on the Security page
     (`https://poruke.bicstl.com/sigurnost/drive/povratak/`, or the portal address you use) → Create.
3. Render → Environment: add `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` from step 2, save
   (Render redeploys).
4. Security page → **Connect Google Drive** → choose the account → Allow. Then **Back up now**.

The site only gets the `drive.file` permission: it sees the backup folder it created and nothing
else in that Drive.

**Opening a backup.** On a Mac use Keka or The Unarchiver (Archive Utility can't open AES ZIPs)
with the backup password. Inside is `bic-backup.json`.

**Restoring.**
- Mistake in the last 3 days (7 on a Pro workspace): use Render's own point-in-time recovery
  (database → Recovery). It creates a new database as it was at the moment you choose.
- Anything older, or the Render database is gone: create a new Render Postgres database, then on
  a computer with this project:
  ```
  export DATABASE_URL="<External Database URL of the NEW database>"
  python manage.py migrate
  python manage.py restore_backup bic-backup-2026-12-14-0200.zip --check            # look inside first
  python manage.py restore_backup bic-backup-2026-12-14-0200.zip --replace-everything
  ```
  (it asks for nothing: the password comes from `BACKUP_PASSPHRASE` or `--passphrase`), then
  point the web service's `DATABASE_URL` at the new database.

**Only administrators** can delete receipts and delete users (Users and access → a user → "Delete this
user"; type the username to confirm). Receipts, messages and logs of a deleted user stay; only
their name on them becomes empty, so deactivating ("Can sign in" off) is usually better.

**Deleted receipts** go to a trash (Donations → All donations → Deleted receipts) and can be
restored exactly as they were for 30 days. A user may delete at most 10 receipts an hour (change it
on the Security page); the next try is refused and texted.

**Alerts** (texts to the phones on the Security page, at most 20 an hour): receipt deleted, import
undone, too many deletes, sign-in locked, someone made administrator, a user deleted, backup failed or downloaded,
Google Drive connected or disconnected, two-step sign-in reset, recovery code used.

**Sign-in.** Five wrong passwords lock a username for 15 minutes (20 from one address lock that
address) – on the normal sign-in page and on /admin/.

**Two-step sign-in (built, switched off for now).** To turn it on, set `SIGURNOST_REQUIRE_2FA=1` on
Render. Then administrators, Poruke administrators and
users with "Funds, signers, numbering, imports and voiding receipts" must also enter a 6-digit code
from an authenticator app (Google Authenticator, Microsoft Authenticator, 1Password). They set it
up at their next sign-in and get 10 one-time recovery codes. Lost phone and codes: an administrator
presses **Reset** on the Security page, or on the server: `python manage.py reset_2fa <username>`.

## Moving from Textedly

1. Export every Textedly group **and** the unsubscribed contacts to CSV. Note each keyword.
2. Ask Textedly whether the number can be ported out. If yes, port it to Twilio; if not, use the new number.
3. **Import contacts** with `SMS_BACKEND=console`; set the opt-in source to “Textedly subscriber”.
   Check counts against Textedly.
4. From Textedly, send a last message announcing the new number (“save it as BIC”).
5. Switch to `twilio`, test with staff, then send the first real message.
6. Recreate the keywords on the lists, run both for about two weeks, then cancel Textedly.

## Project layout

```
config/                 settings, urls (all secrets from environment variables)
poruke/models.py        Contact, ContactList, Membership, Message, Recipient, Inbound, MediaFile, ImportJob, AppSettings
poruke/services/
  text.py               STOP line, placeholders, transliteration, SMS segment counting
  links.py              short-link detection
  phones.py             US phone normalizing (+1XXXXXXXXXX)
  audience.py           lists → unique people who can be texted
  sender.py             queue, send loop, quiet hours, daily limit, Twilio error handling
  inbound.py            replies, STOP/START/HELP, keywords, delivery status
  importer.py           CSV/Excel import
  backends.py           console (simulation) and Twilio
  media.py              picture resizing
poruke/views/           screens
poruke/static/poruke/   app.css, compose.js (live SMS counter)
templates/              pages (registration/login.html = home page)
locale/bs/              Bosnian translations (.po source, .mo compiled)
tools/translations.py   checks and compiles translations (poruke, pristup, donacije)
pristup/                users and access rights per module (see SEPARATION.md)
donacije/               donations, members, people, life events, donor portal (see SEPARATION.md)
  services/core.py      receipt numbers, save, void
  services/imports.py   QuickBooks and Excel imports
  services/events.py    life events and what they change
  services/autolists.py automatic Poruke lists
  services/portal.py    donor portal sign-in codes
bin/start.sh            Render start: migrate, sender loop, gunicorn
render.yaml             Render Blueprint
```

## Costs (Nov 2026)

- Render: about $13/month (web $7 + Postgres $6); +$7 for a separate worker if needed.
- Twilio: about 1.2¢ per SMS part and about 3¢ per MMS, carrier fees included, plus A2P campaign fees.

## Fundraising page (/fundraising)

Public page: portal.bicstl.com/fundraising (no sign-in). Settings: Donation settings → Fundraising (donation administrators).

1. Choose the funds that count, the dates, the goal and the texts; tick "Public page on" and save.
2. Starting amount (money collected before the campaign): enter it with a reason; every change is kept with name and time.
3. Donors show by household name. Under "Donors on the page" tick Anonymous or Hide amounts, or type a public name, when a donor asks.
4. "Preview public page" shows the page as visitors will see it, also while it is off.
5. "Check against the donation records" lists the total per fund, with links to Reports → Detailed list; Excel/CSV download.

Counted: active receipts (not void, not deleted) in the chosen funds, dated within the campaign; in-kind gifts are left out.
The page refreshes its numbers every minute. Alerts go by text to the phones on Security and backups.
