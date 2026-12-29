# AndroidMessage487 Webhook Integration Guide (v0.1)

> **Status notice:** This guide documents the wire contract derived from the public source of
> [AndroidMessage487 v1.2.1](https://github.com/andre487/AndroidMessage487) (MIT, commit
> `eab80f37e9f4e968db6e67a6509ee3d5f19b856d`), plus the `notification_key` field added in v1.3.0. The
> v1.2.1 app was run on an Android 15 emulator to test its duplicate filter (below). **Delivery from a
> running collector to this webhook and physical device validation are still pending.** Do not assume live device compatibility
> before verifying against your own Android device and official statement export.

## Security warning

`Authorization: Bearer <token>` proves an **authorized sender**, **never settled funds**. A
delivered notification is only an observation until it is corroborated against an independent
financial statement CSV. The same token protects `/`, `/api/summary`, and `/api/outcomes` when
the server binds off loopback; loopback keeps the dashboard anonymous. Bearer over plain HTTP is
not encrypted and a browser cannot send the header by itself, so view the dashboard over loopback
or a tunnel.

## Critical collector setting: disable content-based deduplication

In AndroidMessage487, **disable content-based deduplication**. Two legitimate customers can pay
the exact same amount (for example, two `S/ 25.00` payments) seconds apart. Content-based
deduplication in the collector would silently drop the second legitimate payment.

The filter is on by default with a one-second window. Observed with v1.2.1 on an Android 15 emulator,
posting synthetic notifications with different tags:

| Filter | Notifications posted | Queued by the collector |
|---|---|---|
| On | 2 with the same text | 1 |
| Off | 2 with the same text | 2 |
| On | 2 with different amounts | 2 |

The server cannot detect or recover a notification the phone never sent.

`payment-reconciliation` handles retries strictly by `(transport_scope, source_event_id)` plus
canonical payload hash:

- Same `event_id` + identical canonical payload -> `200 OK` (no-op replay, `replay_count += 1`).
- Same `event_id` + different canonical payload -> `409 Conflict` (recorded as `EVENT_ID_CONFLICT`).
- Different `event_id` + identical amount/text -> `202 Accepted` (preserved as two separate
  deliveries).

## Collector configuration

1. Start the server with a strong bearer token:

   ```bash
   export PAYRECON_WEBHOOK_TOKEN="replace-with-a-long-random-secret"
   payment-reconciliation serve --db payments.sqlite3 --host 127.0.0.1 --port 8000
   ```

   If `PAYRECON_WEBHOOK_TOKEN` is unset or empty, the server refuses to start (fail closed).

2. Point AndroidMessage487's webhook destination to:
   - **URL:** `https://<your-host>/webhooks/android-message487`
   - **Method:** `POST`
   - **Headers:**
     - `Content-Type: application/json`
     - `Authorization: Bearer <your-token>`
   - **Content-based deduplication:** **OFF**

## Expected payload (`sample-payload.json`)

See [`sample-payload.json`](sample-payload.json). Required fields:

- `schema_version`: JSON integer `1` (string `"1"` is rejected with `422`)
- `event_id`: opaque device-scoped ID (`1..128` chars of `[A-Za-z0-9_.:-]`)
- `device_id`, `device_code`, `message_type`, `occurred_at` (UTC ISO-8601), `source`, `source_name`, `text`
- Optional nullable fields: `title`, `sender`, `channel_id`, `notification_key` (absent and `null` hash
  identically). `notification_key` arrives from v1.3.0 onwards and never identifies a payment, because
  Android can reuse it

Notifications with pictures are not supported. The collector adds an `images` field to them and the
server answers `422`, so check the collector's **Journal** for failed deliveries.

## Testing locally with `curl`

```bash
curl -i -X POST http://127.0.0.1:8000/webhooks/android-message487 \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $PAYRECON_WEBHOOK_TOKEN" \
  --data @examples/android-message487/sample-payload.json
```

Expected responses:
- First delivery: `202 Accepted` with `{"status": "accepted", "event_id": "9f0c1d2b7a4e4c53b0f1a4d8c0e9b712"}`
- Exact retry: `200 OK` with the same JSON body (so the collector stops retrying)
- Mutated retry with same `event_id`: `409 Conflict` with `{"status": "conflict", "delivery_id": "dlv_..."}`
