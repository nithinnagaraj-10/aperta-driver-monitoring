# Emergency safety net

Aperta can alert people you trust if you stop responding while driving.
This page explains exactly what happens, what is implemented, and what needs
configuration.

## The workflow

```mermaid
stateDiagram-v2
    [*] --> Idle
    Idle --> Countdown: alert level = emergency<br/>(eyes closed ≥ 4 s, or critical alarm<br/>unanswered for 10 s)
    Countdown --> Idle: "I'm OK" / Space<br/>(no re-trigger for 60 s)
    Countdown --> Idle: attentive again for 5 s
    Countdown --> Dispatching: countdown (15 s) expires
    Idle --> Dispatching: SOS button
    Dispatching --> Notified: every contact × every configured channel
    Notified --> Idle: "I'm OK — tell my contacts" (sends all-clear)
```

* During the countdown the screen turns red with a siren and a large
  **I'm OK** button (Space also works).
* Contacts are never alerted twice within 5 minutes (configurable).
* Every step is written to the `emergency_log` table and shown under
  *Safety net → Recent safety activity*.

## Delivery channels

| Channel | Setup | Notes |
|---|---|---|
| **ntfy push** | Nothing. The contact installs the free ntfy app (Android/iOS/web) and subscribes to a topic name you both choose, e.g. `ravi-aperta-7f3k`. | Works out of the box. Use a hard-to-guess topic: anyone who knows it can read it. Self-host by changing *ntfy server* in Settings. |
| **Webhook** | Paste a URL in *Settings → Emergency workflow → Webhook URL*. | Sends JSON with `text`, `content`, `title`, `message`, `location_url` - works with Slack and Discord incoming webhooks, Teams, IFTTT, Zapier, Home Assistant. |
| **Email** | Copy `.env.example` to `.env` and fill in `DS_SMTP_*`. Gmail (free): turn on 2-Step Verification, create an App Password at myaccount.google.com/apppasswords, use it as `DS_SMTP_PASSWORD`. | Sent with STARTTLS (port 587) or SSL (465). |
| **SMS** | A Twilio account; fill in `TWILIO_*` in `.env`. | Paid service; trial accounts can only text verified numbers. |
| **Telegram** | Free. Create a bot with @BotFather, put its token in `TELEGRAM_BOT_TOKEN` in `.env`. Each contact opens the bot and taps **Start** once, then gets their chat ID from @userinfobot and you enter it in the contact form. | Recommended free alternative to SMS: instant phone notification with sound. A bot cannot message someone who has not pressed Start. |

Use **Send test alert** after setting up a contact. Test messages are clearly
labelled as tests.

## Location

Turn on *Share location during sessions* on the Safety net tab. The browser
asks for permission (it works on `localhost`). The position is sent to the
local server every ~8 s and is included as a Google Maps link **only** in an
emergency alert. GPS speed is also shown on the Drive tab.

## What Aperta does *not* do

* **It never calls emergency services automatically.** False automated calls
  to 112/911 are a real harm, and doing this properly requires a certified
  eCall module. The emergency number (Settings, default 112) is shown on
  screen and included in the message to your contacts.
* It does not control the vehicle - see [VEHICLE_INTEGRATION.md](VEHICLE_INTEGRATION.md).

## Ideas for real-world integrations

* **Android companion**: forward ntfy alerts to an automation app to place a
  phone call to the contact.
* **eCall / ERA-GLONASS / AIS-140 devices**: commercial in-vehicle units with
  certified emergency-call capability could be triggered through their APIs by
  a new `Channel` subclass in `notifiers.py`.
* **Fleet back-ends**: the webhook channel already fits most fleet-management
  incident APIs.
