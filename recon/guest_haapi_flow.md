# Guest Haapi Flow Evidence

Polite probe. All secrets/tokens redacted. No secrets written to disk.

## Summary
```json
{
  "ok": false,
  "stage": "authorize",
  "reason": "no_code_captured",
  "authorize_status": 202,
  "cloudfront_block": true,
  "waf_challenge": true,
  "redirects": 0,
  "requests": 2
}
```

## Requests
```json
[
  {
    "name": "create_guest",
    "method": "POST",
    "url": "https://auth.ankama.com/token/create-guest",
    "status": 200,
    "dt_s": 0.313,
    "cloudfront_block": false,
    "headers": {
      "Content-Type": "application/json",
      "Transfer-Encoding": "chunked",
      "Connection": "close",
      "Date": "Tue, 01 Dec 2026 19:54:26 GMT",
      "Cache-Control": "no-cache, no-store, max-age=0, stale-if-error=0",
      "Access-Control-Allow-Origin": "*",
      "x-frame-options": "deny",
      "content-security-policy": "frame-ancestors 'none'; script-src 'self' https://*.awswaf.com 'unsafe-inline'",
      "Expires": "Thu, 01 Jan 1970 00:00:00 GMT",
      "X-Cache": "Miss from cloudfront",
      "Via": "1.1 7065d28943b00dc8f0f0d2567fae7a40.cloudfront.net (CloudFront)",
      "X-Amz-Cf-Pop": "MAD53-P5",
      "X-Amz-Cf-Id": "EQMs4CTMWrZfQU4DQLFpDTjAxLjMUpuuZq9gNnGtf42FeUON90u6FQ=="
    },
    "body_preview": "{\"token\": \"gf6Q9A...(len=43)\"}",
    "body_keys": [
      "token"
    ],
    "body_redacted": {
      "token": "gf6Q9A...(len=17)"
    }
  },
  {
    "name": "authorize_guest",
    "method": "GET",
    "url": "https://auth.ankama.com/login/ankama-guest",
    "status": 202,
    "cloudfront_block": false,
    "redirects": 0,
    "code_found": false,
    "code_location_redacted": null,
    "chain": [
      {
        "url": "https://auth.ankama.com/login/ankama-guest?client_id=18&code_challenge=G14zBhNaQiiruN0koiAjFDTAI1bC4n1D-n2ipPF0Ng8&redirect_uri=https%3A%2F%2Fdt-proxy-production-login.ankama-games.com%2Fauthorized&origin_tracker=https%3A%2F%2Fwww.dofus-touch.com%2F&token=gf6Q9A...%28len%3D43%29",
        "status": 202,
        "dt_s": 0.131,
        "headers": {
          "Server": "CloudFront",
          "Date": "Tue, 01 Dec 2026 19:54:27 GMT",
          "Content-Length": "1999",
          "Connection": "close",
          "x-amzn-waf-action": "challenge",
          "Cache-Control": "no-store, max-age=0",
          "Content-Type": "text/html; charset=UTF-8",
          "Access-Control-Allow-Origin": "*",
          "Access-Control-Max-Age": "86400",
          "Access-Control-Allow-Methods": "OPTIONS,GET,POST",
          "Access-Control-Expose-Headers": "x-amzn-waf-action",
          "X-Cache": "Error from cloudfront",
          "Via": "1.1 459ddf861f3e1bcfd796a705eaab9f9e.cloudfront.net (CloudFront)",
          "X-Amz-Cf-Pop": "MAD53-P5",
          "X-Amz-Cf-Id": "fkoYcDMrnyz1FbPLOxECcpL4K4m4udCm7Y0hCMrAWXU91cV01jlXZg=="
        },
        "body_preview": "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n    <meta charset=\"utf-8\">\n    <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n    <title></title>\n    <style>\n        body {\n            font-family: \"Arial\";\n        }\n    </style>\n    <script type=\"text/javascript\">\n    window.awsWafCookieDomainList = [];\n    window.gokuProps = {\n\"key\":\"[REDACTED]\",\n          \"iv\":\"[REDACTED]\",\n          \"context\":\"F1JYvioBojKIXOuBhWj/LZGCK0zc3ZVIrHZgpzn8eSWEifYpTtSBdw4NhsvxtQfsWjrFP2ZvilptaI39xslo/AXNP9rODCeVcONk0F806h11zKqb3KAP9UR5liVPZgRdrw6ydf7dKPW61...(truncated,len=1999)",
        "cloudfront_block": true,
        "waf_challenge": true
      }
    ]
  }
]
```

## Notes
- Flow: create-guest -> OAuth PKCE authorize (ankama-guest) -> token exchange -> Account/Account -> RefreshApiKey -> CreateToken.
- WAF/CloudFront may block authorize or token endpoints; status/headers/body previews are captured redacted.
- Any obtained token/ticket is reported only as presence/length in this file.
