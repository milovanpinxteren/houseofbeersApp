# S3 media migration plan

Status: prepared, not scheduled. No code changes in this doc.

Docs convention note: `docs/` at repo root is currently a flat list of
standalone markdown files (`birthday-notifications-design.md`,
`livestream-guide.md`, etc.) — no existing `docs/plans/` directory. This file
starts `docs/plans/` for forward-looking, not-yet-scheduled plans, kept apart
from the "design doc for a shipped feature" pattern the rest of `docs/`
follows. Promote to a real convention if a second plan doc shows up.

## 1. Why

- **Dokku's container filesystem is ephemeral.** Every deploy ships a fresh
  container; anything written to local disk outside the repo/DB is gone on
  the next deploy. The backend never writes user binary files today, so this
  has never bitten us.
- **Hetzner migration target.** The stack is slated to eventually move off
  Dokku onto Hetzner. S3-compatible object storage (Hetzner Object Storage)
  is the right home for user media regardless of compute host, so this work
  is useful before, during, and after that move — not contingent on it.
- **Feature driver: image uploads in community chat** (DMs + group chat).
  The first planned use of user-uploaded binary files. Needs storage that
  survives deploys, which rules out local disk on Dokku.

This doc is the checklist so the work is "follow the steps" later.

## 2. Current state (verified against the code)

- **Storage config** — `backend/config/settings.py:118-125`, Django 5's
  `STORAGES` dict:
  ```python
  STORAGES = {
      "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
      "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
  }
  ```
  `MEDIA_ROOT`/`MEDIA_URL` are not defined anywhere (grep-confirmed). No
  legacy `DEFAULT_FILE_STORAGE`.
- **Settings idiom**: `backend/config/settings.py:7`,
  `from decouple import config, Csv`; env-driven settings use `config(...)`
  throughout. New settings should follow this.
- **Dependencies**: `backend/requirements.txt` has no `Pillow`,
  `django-storages`, or `boto3`/`botocore`. It pins `celery[redis]==5.6.3`,
  `kombu==5.6.2`, `redis==5.3.1` exactly on purpose (see comment block) —
  don't touch that block for this work.
- **Zero binary file uploads in the backend** (grep-confirmed: no
  `ImageField`, `FileField`, `upload_to`, `request.FILES`,
  `MultiPartParser`). Every image is a `URLField` to an external CDN:
  `Group.image_url` (`backend/community/models.py:164`),
  `Message.beer_image_url` (`:148`), `GroupMessage.beer_image_url` (`:218`),
  `Post.beer_image_url` (`:43`).
- **Message models** (`backend/community/models.py`):
  `Message` lines 134-158 (`conversation` FK, `sender` FK,
  `content = TextField(max_length=1000)`, denormalised `beer_*` fields,
  `is_read`, `created_at`); `GroupMessage` lines 206-227 (same shape, `group`
  FK instead of `conversation`, no `is_read`).
- **Send paths**, both splat the same serializer into `.create()`:
  `SendMessageView.post` (`backend/community/views.py:537-563`, create call
  at 553-555) and `GroupSendMessageView.post` (`:789-815`, create call at
  807-809). `SendMessageSerializer`
  (`backend/community/serializers.py:198-203`) is a plain
  `serializers.Serializer` with `content`, `beer_id`, `beer_title`,
  `beer_image_url`, `beer_style`. One field added here plus the two models
  wires up DM and group image sends together — no per-surface duplication.
- **Test idiom**: `@override_settings(STORAGES={'default': {'BACKEND':
  'django.core.files.storage.FileSystemStorage'}, 'staticfiles': {...
  StaticFilesStorage}})`, used at `backend/events/tests.py:842,1406,1632,1736`,
  `test_payments.py:228`, `test_fulfillment.py:385`,
  `backend/loyalty/test_studio.py:38`, `test_points_tool.py:34`,
  `test_campaign_e2e.py:76`, `test_audience.py:352`,
  `test_campaign_api.py:183`. Reuse this pattern for new storage tests.
- **Mobile**:
  - No `expo-image-picker`, `expo-camera`, `expo-file-system` in
    `mobile/package.json` — picking/capturing an image is new surface area.
  - `apiFetch` (`mobile/src/api/client.ts:136-199`) always sets
    `'Content-Type': 'application/json'` then spreads `options.headers` on
    top. A multipart body must send **no** `Content-Type` (fetch/RN sets the
    boundary itself) — needs a dedicated path, see step 11.
    `mobile/src/api/community.ts` is JSON-only today.
  - `MessageComposer.tsx` is emoji-toggle + `TextInput` + send button only —
    no attach affordance.
  - `MessageBubble.tsx` renders a "beer in message" chip (lines 88-94,
    styles 197-207: icon + beer title text) — the only precedent for
    non-text content in a bubble, but it's text-only; it does not render
    `beer_image_url` as an image anywhere. An attachment would be the first
    real `<Image>` in a bubble.
  - No lightbox/full-screen image viewer exists anywhere in `mobile/src`
    (grep-confirmed).
  - `Avatar.tsx` generates monogram avatars (`initialsOf()`, ~line 21) —
    no avatar upload path, and this plan doesn't add one (see Out of scope).

## 3. Target architecture

**Bucket**: Hetzner Object Storage (S3-compatible). `django-storages`'s S3
backend needs `AWS_S3_ENDPOINT_URL` set explicitly (Hetzner, not AWS).

**Private vs public — recommend private bucket, presigned URLs.** Chat
images are DMs/private groups, not marketing assets; a public-read bucket
makes every image fetchable forever by anyone with the URL, no revocation.
`django-storages` returns presigned URLs by default (`AWS_QUERYSTRING_AUTH =
True`) with no extra code — `.url()` just works. A presigned URL expiring
(e.g. `AWS_QUERYSTRING_EXPIRE = 3600`) is fine for a chat feed re-fetched per
screen visit, same as how `beer_image_url` is already re-fetched from
Shopify/Untappd each time rather than cached forever. If a public-read need
shows up later (e.g. embeddable group avatars), use a separate bucket/prefix
— don't widen this one's ACL for an unrelated feature.

**Validation**: size cap (e.g. 8 MB) rejected server-side in
`validate_image()` — never trust client-side compression. MIME whitelist
(`image/jpeg`, `image/png`, `image/webp`) validated by opening the actual
bytes (Pillow's `Image.open()` + `.verify()`), not the client's
`Content-Type` header. Confirm the existing `CommunityMessageRateThrottle`
(on both `SendMessageView` and `GroupSendMessageView`,
`backend/community/views.py:539,791`) still covers image sends — favors one
combined multipart send-with-image request over a separate "upload then
reference" endpoint, so the throttle isn't bypassed.

**Server-side downscaling — recommend yes, add Pillow.** Phone photos run
3-12 MB; nothing here needs more than a few hundred KB. Server-side (not
trusted client resize) holds regardless of client version/platform. Pillow
is also needed for MIME verification, so it's not bought for resizing alone.
Target: max long-edge ~1600px, re-encode to JPEG (or PNG if transparent),
strip EXIF (also drops GPS location — a privacy win). Store one size only —
a thumbnail/full-size pair is complexity this doesn't need yet; ~1600px
serves both the in-bubble thumbnail and the lightbox view.

## 4. Migration checklist

Steps 1-6 (storage plumbing) ship independently, well before 7-13 (the
upload feature) — see Rollout order.

1. **`backend/requirements.txt`** — add `django-storages[s3]>=1.14,<2.0` and
   `Pillow>=10.0,<12.0`. Do not touch the celery/kombu/redis pin block.

2. **`backend/config/settings.py`** — add S3 env vars via `config(...)`
   (same idiom as `SHOPIFY_STORE_URL`, `DATABASE_URL`):
   `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_STORAGE_BUCKET_NAME`,
   `AWS_S3_ENDPOINT_URL`, `AWS_S3_REGION_NAME`, plus `AWS_DEFAULT_ACL = None`,
   `AWS_QUERYSTRING_AUTH = True`, `AWS_QUERYSTRING_EXPIRE = 3600`,
   `AWS_S3_FILE_OVERWRITE = False`. Gate `STORAGES["default"]` on
   `USE_S3 = config('USE_S3', default=False, cast=bool)`: when true, swap to
   `storages.backends.s3.S3Storage`; when false, keep `FileSystemStorage`
   and set `MEDIA_ROOT = BASE_DIR / 'media'`, `MEDIA_URL = '/media/'` as a
   local-dev fallback (these two aren't needed once `USE_S3` is on — S3
   serves its own URLs). This is what actually changes lines 118-125;
   leave `staticfiles` (WhiteNoise) untouched. For local dev, add
   `+ static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)` to
   `backend/config/urls.py` so `runserver` can serve uploaded files.

3. **`backend/.env.example`** (already exists) — add `USE_S3`,
   `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, `S3_BUCKET_NAME`,
   `S3_ENDPOINT_URL`, `S3_REGION_NAME` keys (blank values). Production values
   go via `dokku config:set houseofbeers-api KEY=value` per the pattern
   already documented in the root `CLAUDE.md` Environment Variables section
   — never commit real credentials.

4. **Smoke-test storage in isolation** before touching chat models: a
   throwaway Django shell check (`default_storage.save(...)`,
   `.url(...)`) against the real bucket once credentials exist. No file
   changes — a manual gate before step 5.

5. **Hetzner-side bucket/CORS setup** (outside this repo): create the
   bucket, keep it private, add CORS for `app.houseofbeers.nl` only if the
   PWA will ever fetch images directly rather than through API-minted
   presigned URLs (likely unnecessary — verify, don't assume).

6. **Stop here if the feature isn't prioritized yet.** Storage can store
   files durably with nothing using it. Safe shippable checkpoint.

--- Chat image upload feature (7-13) ---

7. **Models** (`backend/community/models.py`) — add
   `image = models.ImageField(upload_to='chat/dm/%Y/%m/', blank=True,
   null=True)` to `Message` (134-158) and the same with
   `upload_to='chat/group/%Y/%m/'` to `GroupMessage` (206-227). New
   migration (`makemigrations community`). Decide whether `content` becomes
   allowed-blank for image-only messages — today
   `SendMessageSerializer.content` is a required `CharField`.

8. **Serializer** (`backend/community/serializers.py`) — add
   `image = serializers.ImageField(required=False, allow_null=True)` to
   `SendMessageSerializer` (198-203) with a `validate_image()` doing the
   size/MIME checks from section 3. Add `image_url` as a
   `SerializerMethodField` on `MessageSerializer` (a `ModelSerializer`,
   class starts line 185) and its `GroupMessageSerializer` counterpart
   (class starts line 255), returning `obj.image.url if obj.image else
   None` — naturally presigned per the storage config.

9. **Views** (`backend/community/views.py`) — add
   `parser_classes = [MultiPartParser, FormParser]` to `SendMessageView`
   (537) and `GroupSendMessageView` (789); DRF's default is JSON-only. Put
   the Pillow downscale in `validate_image()` or a small shared helper so
   both views use it. Re-verify `CommunityMessageRateThrottle` (already
   declared on both, lines 539/791) still applies — DRF throttles are
   parser-agnostic, but add a test to confirm.

10. **Mobile: dependency + picker** — add `expo-image-picker` to
    `mobile/package.json` (ask first — Hard Rule 5, dependency addition).
    **Web caveat**: `expo-image-picker` camera capture doesn't work on web,
    only library/file selection does. Since the PWA is the primary platform
    now, the composer's attach action must treat library selection as the
    baseline and camera capture as native-only bonus.

11. **Mobile: upload path** — `apiFetch` hardcodes
    `'Content-Type': 'application/json'` before merging `options.headers`
    (`mobile/src/api/client.ts:136-199`). Add a separate
    `apiFetchMultipart()` helper that builds `FormData` and omits the JSON
    content-type entirely, rather than branching the existing function —
    keeps all current JSON call sites in `mobile/src/api/community.ts`
    untouched. Add an `image` param to the send-message functions there,
    building `FormData` with `content` + `image` and calling the new
    helper.

12. **Mobile: UI** — `MessageComposer.tsx`: attach button next to the emoji
    toggle, opens the picker, shows a pending-attachment thumbnail before
    send. `MessageBubble.tsx`: new image-render branch (the `beerInMsg` chip
    at lines 88-94 is a text-only precedent, not image-rendering code to
    extend). New lightbox: none exists — build a minimal full-screen
    tap-to-view modal scoped to chat images; skip pinch-zoom unless needed;
    ask first if a library beats hand-rolling it.

13. **Tests** — backend tests touching `Message`/`GroupMessage` with an
    image need the `@override_settings(STORAGES={...})` idiom from section 2
    (plain `FileSystemStorage`, same files listed there). Cover: size-limit
    rejection, MIME whitelist rejection, successful downscale, `image_url`
    round-trip through both send views. Mobile: no existing test harness was
    found for the chat components — confirm one exists before assuming
    "add tests" means extending vs. building from scratch.

## 5. Rollout order

1. Ship steps 1-6 on any quiet backend deploy window — zero user-facing risk
   since nothing references the new storage yet.
2. Pick up steps 7-13 as their own scoped piece of work once image chat is
   actually prioritized.

The Hetzner host migration and this storage migration are decoupled —
whichever happens first doesn't block the other. Only `AWS_S3_ENDPOINT_URL`
and credentials would move with a host change, not the code.

## 6. Out of scope

- **Avatar uploads.** `Avatar.tsx` generates monograms client-side; no
  avatar-photo upload path is added here.
- **Moderation of uploaded images.** No NSFW scanning or report/flag flow
  proposed. Shipping without one is a decision to make explicitly at feature
  time, not an oversight of this plan.
- **Video.** Only still images (JPEG/PNG/WebP) are in scope.
