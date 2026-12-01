# auth probe BLOCKED

cold=True
ok_both_guest_200=True
ticket_obtained=False

## run1
```json
{
  "t0": 1796153927.6414156,
  "create_guest_status": 200,
  "guest_token": "uaITNi...(len=43)",
  "create_api_key_status": 422,
  "create_api_key_body_keys": [
    "status",
    "message"
  ],
  "apikey": null,
  "create_token_status": 403,
  "create_token_body_keys": [
    "status",
    "message"
  ],
  "ticket": null,
  "dt": 0.672
}
```

## run2
```json
{
  "t0": 1796153930.3132675,
  "create_guest_status": 200,
  "guest_token": "37r5dW...(len=43)",
  "create_api_key_status": 422,
  "create_api_key_body_keys": [
    "status",
    "message"
  ],
  "apikey": null,
  "create_token_status": 403,
  "create_token_body_keys": [
    "status",
    "message"
  ],
  "ticket": null,
  "dt": 0.468
}
```

Notes: tickets/tokens redacted. This probe records observed status/body shape only.
