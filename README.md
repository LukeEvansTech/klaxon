# Klaxon

What is wrong right now. Klaxon reads [Alertmanager](https://github.com/prometheus/alertmanager)
and shows its active alerts on a page and an iPhone, lets you silence one, keeps a history of what
fired and for how long, and sends Alertmanager's notifications to the phone through Apple's push
service.

A push message says what was wrong when it was sent. Klaxon shows what still is.

## How it works

- **Now** is read from Alertmanager each time it is opened, worst first. Silenced and inhibited
  alerts, and those routed to a receiver named `null`, are kept apart and say why.
- If Alertmanager does not answer, Klaxon says so. It never shows that as nothing firing. It also
  says when the always-firing `Watchdog` alert is missing.
- **Silence** covers that one alert, by all its labels, for 4 hours, 1 day or 1 week. An alert that
  first fires later with the same labels and one more is covered too: Alertmanager has no way to
  say otherwise.
- **Silence by label** covers every alert that shares the labels you tick, such as the rule's name
  alone, until a time you choose within a year. It starts from any alert, one that cleared included.
- **Silences** lists every silence Alertmanager holds, who made it and how many firing alerts it
  covers, and ends any of them. One that another program keeps, such as an operator in a cluster,
  comes back.
- **Copy alert** and **Share alert** give the whole alert as plain text (its words, times in UTC,
  links and labels), to paste into a chat or a coding assistant.
- **Links** come from the alert's rule. The annotations `link_url` and `link_name` add an "Open
  <name>" button for the app the alert is about; `runbook_url` adds "Open runbook".
- **History** comes from a read every 30 seconds. An alert is kept for a year after it clears.
- **Noisiest** lists the 20 rules that fired most often in the history, and for how long in all.
- **Reports** counts the history: this month against last, alerts each week, what they were about
  most often, how long they lasted, the hour they began and their severity. An alert that fires
  again is counted again, and the `Watchdog` never is. A note under each title says what it covers.
  It names a storm: ten or more firings of one rule in one day that are a third or more of what
  the chart counts, when that covers a week or more. Nothing that began after the last good read
  is counted, and every note says so when that read is over an hour ago. What fired and cleared
  while Alertmanager could not be read is in no count.
- **Notifications** are Alertmanager's own: its routes still decide what is sent, how it is grouped
  and how often it repeats. A critical alert is time-sensitive, one that clears makes no sound and
  replaces the alert that said it fired.
- A notification that reached no phone is answered 503, so Alertmanager tries again and counts the
  failure in its own metrics.
- A phone that has not opened the app for 90 days (`APNS_KEEP_DAYS`) is dropped at the next send and
  registers again when it is opened. `push-forget` removes one phone at once (see Run it).

## Run it

```sh
pip install -r requirements.txt
python scripts/demo.py 8099             # an invented Alertmanager, on http://127.0.0.1:8099
python -m klaxon                        # the real thing, on port 8080
python -m klaxon push-test              # one test alert to every registered phone
python -m klaxon push-forget a1b2c3d4   # remove the one phone push-test shows as a1b2c3d4
```

Point an Alertmanager receiver at it:

```yaml
receivers:
  - name: phone
    webhook_configs:
      - url: http://klaxon:8080/hooks/alertmanager
        send_resolved: true
```

Klaxon answers only to the names it is told. For the address above, set
`KLAXON_ALLOWED_HOSTS=klaxon`.

## Settings

| Variable                                                            | Default                 | What it is                                                |
| ------------------------------------------------------------------- | ----------------------- | --------------------------------------------------------- |
| `KLAXON_ALERTMANAGER`                                               | `http://127.0.0.1:9093` | Alertmanager's address, with any path prefix              |
| `KLAXON_EVERY`                                                      | `30`                    | Seconds between two reads for the history, 5 to 60        |
| `KLAXON_WATCHDOG`                                                   | `Watchdog`              | The alert that always fires                               |
| `KLAXON_DATA`                                                       | `data`                  | The folder the database is kept in                        |
| `KLAXON_PUBLIC_URL`                                                 |                         | The address people open                                   |
| `KLAXON_ALLOWED_HOSTS`                                              |                         | More hostnames to answer to. Neither set: localhost only  |
| `KLAXON_TZ`                                                         | `Europe/London`         | The time zone of the times shown                          |
| `KLAXON_SIGN_OUT_URL`                                               |                         | Adds a Sign out link                                      |
| `APNS_KEY_ID`, `APNS_TEAM_ID`, `APNS_PRIVATE_KEY_B64`, `APNS_TOPIC` |                         | Apple's push key and the app's bundle ID; all four or off |
| `APNS_KEEP_DAYS`                                                    | `90`                    | Days a phone is kept without being opened; `0`: always    |

With neither `KLAXON_PUBLIC_URL` nor `KLAXON_ALLOWED_HOSTS` set, Klaxon answers only to `localhost`,
`127.0.0.1` and `::1`. Set one of them to open it under another name or address. `/health` and
`/metrics` answer under any name.

Klaxon has no sign-in of its own, and anyone who can reach it can silence an alert. Put it behind a
sign-in, and let only Alertmanager reach the webhook without one.

## The phone's routes

| Route                                | What it does                                                |
| ------------------------------------ | ----------------------------------------------------------- |
| `GET /api/v1/now`                    | `firing`, `quiet`, `notices` and `read_at`                  |
| `GET /api/v1/history`                | What has cleared, 50 to a page. Takes `q` and `page`        |
| `GET /api/v1/noisiest`               | The 20 rules that fired most often, in `items`              |
| `GET /api/v1/reports`                | The Reports page's figures, in `sections`                   |
| `GET /api/v1/alerts/{id}`            | One alert as it stands, or as it was the last time it fired |
| `GET /api/v1/silences`               | Every silence on or still to start, in `items`              |
| `DELETE /api/v1/silences/{id}`       | Ends one, whoever made it. Answers with the list            |
| `POST /api/v1/alerts/{id}/silence`   | `{"hours": 4}`, 24 or 168. Answers with the alert           |
| `POST /api/v1/alerts/{id}/silences`  | By label: `labels`, `ends_at` and maybe a `comment`         |
| `DELETE /api/v1/alerts/{id}/silence` | Ends a silence made here. Answers with the alert            |

`tests/fixtures/phone` holds real answers, and a test holds the routes to them.
