# STLIC Poruke – community messaging

Text any uploaded list (Announcements, Janaza notices, Members, Sisters, Youth, Volunteers, Board…)
through Twilio, replacing Textedly. Built on the same pattern as STLIC Mekteb: Django on Render,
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

## Languages: Bosanski / English

The app starts in **Bosnian** for everyone (like STLIC Mekteb). The **Bosanski / English**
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
cd stlic_poruke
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

**VS Code:** File → Open Folder → `stlic_poruke`. Choose the `.venv` interpreter when asked.
The Run and Debug panel has **Run server**, **Sender loop**, **Server + sender** and **Run tests**.

Tests: `python manage.py test poruke`

## Deploy on Render (same workspace as Mekteb)

1. Create a new GitHub repository (e.g. `stlic/stlic_poruke`) and push this folder:
   ```bash
   git init && git add . && git commit -m "STLIC Poruke"
   git remote add origin https://github.com/stlic/stlic_poruke.git
   git push -u origin main
   ```
2. Render → **New → Blueprint** → pick the repository. `render.yaml` creates:
   - `stlic-poruke` web service (Starter, $7/mo) – also runs the sender loop
   - `stlic-poruke-db` Postgres (Basic 256 MB, $6/mo)
3. When asked, fill in the `sync: false` variables:
   - `SMS_BACKEND` = `console` for now (switch to `twilio` after the campaign is approved)
   - `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN` – same as Mekteb (or share them via an Environment Group)
   - `TWILIO_MESSAGING_SERVICE_SID` – the **new** STLIC Community service (`MG…`)
   - `ORG_CONTACT_EMAIL`, `ORG_CONTACT_PHONE` – shown on the terms and privacy pages
4. Settings → **Custom Domains** → add `poruke.stlic.org`, then add the CNAME at your DNS
   (Cloudflare: DNS only / grey cloud until verified). This uses your 2nd free domain.
5. Service → **Shell**: `python manage.py createsuperuser`
6. Users: in `/admin/` add users. *Staff status* = admin. A non-staff user who is a
   **manager** on a list can send to that list only. Anyone else can only view.

If sends get large or slow, uncomment the worker in `render.yaml` (+$7/mo) and set
`SENDER_IN_WEB=0` on the web service.

## Twilio setup

1. **Messaging → Services → Create** “STLIC Community”. Buy a new 314 number with SMS + MMS
   and add it to the sender pool.
2. **Incoming messages → Send a webhook**: `https://poruke.stlic.org/twilio/odgovor/` (HTTP POST).
   Delivery status is sent automatically with each text (`/twilio/status/`).
3. **Opt-out**: keep Twilio's default STOP/START/HELP handling. Set the HELP reply, e.g.
   “STLIC community texts. Info: [EMAIL/PHONE]. Msg frequency varies. Msg & data rates may apply. Reply STOP to opt out.”
4. Keep **MMS Converter** on (default), so phones without MMS get a link to the picture.
5. **Regulatory Compliance → new A2P campaign** on the existing STLIC brand, linked to STLIC Community:
   - Use case: Mixed (or Low Volume Mixed if under 2,000 texts a day to T-Mobile)
   - Description: community announcements, events, prayer and janaza notices, programs and
     volunteer requests from St. Louis Islamic Center to people who opted in
   - Opt-in: texting a list keyword to the number, the sign-up form at
     `https://poruke.stlic.org/join/` (checkbox), or written/in-person consent; existing
     Textedly subscribers who opted in there
   - Privacy: `https://poruke.stlic.org/privacy/` · Terms: `https://poruke.stlic.org/terms/`
   - Embedded links: **yes**. Embedded phone numbers: only if you'll use them
   - Sample messages (one with a link, one with a picture):
     - “Selam Amina! STLIC needs volunteers for Community Iftar on Sat, Mar 7. Sign up: https://docs.google.com/forms/d/e/…/viewform Reply STOP to opt out.”
     - “STLIC: Janaza namaz for [name] will be held today after Dhuhr at the masjid. Reply STOP to opt out.” (with flyer picture)
6. When the campaign shows **Verified**, set `SMS_BACKEND=twilio` on Render and send a test to yourself
   from the Preview screen.

T-Mobile's daily limit is shared by every campaign under STLIC's EIN, including Mekteb.
Check the limit in Trust Hub and set it under **Settings → Daily limit**.

## Moving from Textedly

1. Export every Textedly group **and** the unsubscribed contacts to CSV. Note each keyword.
2. Ask Textedly whether the number can be ported out. If yes, port it to Twilio; if not, use the new number.
3. **Import contacts** with `SMS_BACKEND=console`; set the opt-in source to “Textedly subscriber”.
   Check counts against Textedly.
4. From Textedly, send a last message announcing the new number (“save it as STLIC”).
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
tools/translations.py   checks and compiles translations
bin/start.sh            Render start: migrate, sender loop, gunicorn
render.yaml             Render Blueprint
```

## Costs (Nov 2026)

- Render: about $13/month (web $7 + Postgres $6); +$7 for a separate worker if needed.
- Twilio: about 1.2¢ per SMS part and about 3¢ per MMS, carrier fees included, plus A2P campaign fees.
