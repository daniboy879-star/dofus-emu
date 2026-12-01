build=ba39ac83aa03
buildVersion=1.74.14
assetsVersion=3.3.12
staticDataVersion=1.43.23

200-with-rows: 119
200-zero-rows: 4
non-200: 0
403-404: 0

zero-row (must be explained):
- text/en: /data/text returns 200 0B on lang-only probe (empty_expected=true); endpoint requires id/ids for numeric i18n. UI strings are in dictionary/<lang>; numeric nameId/descriptionId bulk fetch deferred to i18n pass.
- text/es: /data/text returns 200 0B on lang-only probe (empty_expected=true); endpoint requires id/ids for numeric i18n. UI strings are in dictionary/<lang>; numeric nameId/descriptionId bulk fetch deferred to i18n pass.
- text/fr: /data/text returns 200 0B on lang-only probe (empty_expected=true); endpoint requires id/ids for numeric i18n. UI strings are in dictionary/<lang>; numeric nameId/descriptionId bulk fetch deferred to i18n pass.
- text/pt: /data/text returns 200 0B on lang-only probe (empty_expected=true); endpoint requires id/ids for numeric i18n. UI strings are in dictionary/<lang>; numeric nameId/descriptionId bulk fetch deferred to i18n pass.
