# Security and trust model

Spotify Circular Display is a home-LAN appliance, not an Internet-facing
Spotify proxy. Network locality reduces exposure, but it is not authorization:
guest, IoT and compromised browser devices can share the same LAN.

## Route boundary

The intentionally low-friction surface is limited to what the shared display
needs for ordinary playback:

- public now-playing/health state;
- metadata and track selection scoped to the album currently on the platter;
- Spotify Connect discovery handled by go-librespot;
- the supported local playback actions and configured public idle choices.

Owner authorization is required for:

- private playlists, saved albums and top-listening rotation;
- OAuth link creation, status and disconnect;
- WLED discovery, status and persistent configuration;
- detailed diagnostics and persistent application configuration.

Physical backlight mutation is stricter: `POST /api/backlight` is accepted only
when both the TCP peer and the literal HTTP Host are loopback. The API accepts a
bounded logical percentage or `idle`/`active` mode, never a device path or raw
HID report.

## Owner authentication

The local kiosk is treated as owner only when its remote address is loopback
and Host is `localhost`, `127.0.0.0/8` or `::1`. Requiring both prevents a web
page using a DNS-rebound hostname from inheriting loopback trust. A request that
carries `Forwarded`, `X-Forwarded-For`, `X-Forwarded-Host`, `X-Forwarded-Proto`
or `Via` is never treated as the kiosk. Waitress strips those headers by default,
so `serve.sh` passes `--no-clear-untrusted-proxy-headers`; keep that flag. The
headers are only ever used to refuse trust.

Remote owner calls require a long random token from `OWNER_TOKEN` or
`security.owner_token`. It can be supplied as either:

```text
Authorization: Bearer <token>
X-Owner-Token: <token>
```

`POST /api/auth/owner` can exchange it for a signed, HttpOnly, SameSite=Lax
session. The cookie contains only a keyed binding to the current owner token,
not the token itself; rotating the configured token immediately revokes old
owner cookies. Auth API responses are `Cache-Control: no-store`. Generate the
value with:

```bash
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
```

Once `public_base_url` is HTTPS the session cookie is `Secure`, which browsers
discard on a plain-HTTP page. Signing in at `http://<pi>:5000/owner` from another
device is then refused with an explanation. Use Settings on the display itself.
Header-token clients are unaffected.

There is intentionally no default/shared password. If no owner token is
configured, non-loopback owner access is unavailable.

## OAuth and receiver-bound profiles

Playback does not require OAuth. Private crate personalization uses an explicit
owner-approved flow:

1. An owner or the trusted local kiosk mints a cryptographically random join
   URL for the active or last authenticated receiver identity. Its 60-bit
   human-typeable token expires after 10 minutes. The token lookup is stored as
   a digest; the kiosk retains only the expiring URL in process memory so it can
   render the same prompt.
   Turning on `spotify_handover` or `allow_web_api_control_fallback` additionally
   requests Spotify playback read/control scopes. Handover asks only household
   accounts for them, never guests.
2. The URL can be consumed once, and only by a GET: link previews that probe
   with HEAD get 405 and do not spend it. Consumption permits one OAuth initiation for
   at most 5 minutes and cannot be promoted to owner scope by query parameters.
3. OAuth uses one-time `state`, PKCE S256 and a 10-minute flow lifetime. The
   captured receiver alias and random process-local epoch must still match at
   initiation, callback and grant publication.
4. The callback requires the authorized `/me.id` to exactly equal the receiver
   username. It stores the grant under Spotify's immutable `/me.account_id`;
   identifiers remain opaque and are never case-folded or Unicode-normalized.
5. Multiple grants coexist. The active receiver alias selects exactly one
   profile, while an unknown, expired or ambiguous alias selects no profile and
   receives only non-private House picks.
6. The default pairing creates a persistent household profile, selected only
   when that same receiver identity returns. It requires reauthorization after
   six calendar months. An owner may instead explicitly mint a bounded guest
   grant; it expires after `guest_session_hours` (12 hours by default, bounded
   to 1–168). Spotify `invalid_grant` removes only the affected profile and
   requires that listener to pair again.
7. Receiver handoff rotates an opaque epoch. Browser shelves, pairing URLs,
   private API requests, launches, caches and in-flight publication are bound
   to it and fail closed when it changes.

A valid stopped receiver session intentionally retains its selected profile so
the listener can launch the next record locally. Shared or public venues should
use explicit guest links with a short TTL for visitors and deliberately
disconnect household profiles that should no longer be retained.

One slow, refused or malformed receiver reply does not change the listener. The
last verified identity is held for about six seconds of continuous failure, so
an in-progress phone link or open shelf survives a brief stall. A definitive
reply (no session, or a different username) takes effect at once, even inside
that window.

After a longer outage, a 204 or a session disconnect there is no listener, and
the idle shelf then **deliberately shows a household library**: the household
member who listened last since the service started, or else the most recently
linked one. This is an owner preference, not a fail-closed state. Anyone at the
display can browse that shelf while nobody is connected. If that is not
acceptable, disconnect household profiles and use guest links; guest grants are
never shown this way. An active but unlinked listener, or an expired grant,
gets House picks only.

Listening history (**Recently spun** and **Deeper cuts**) is recorded only for
linked household accounts, kept separately for each one in the local
`recently_spun.json` (mode `0600`, at most 40 albums each), returned only with
that account's own crate, and erased when the account is disconnected. Guests and
unlinked listeners are never recorded.

The public now-playing and SSE surfaces expose only `profile_state` and the
opaque epoch. They do not return the receiver username, Spotify user ID,
immutable account ID or display name. Owner-only status may return bounded,
non-credential profile metadata for administration.

Older configurations may contain one unbound top-level `refresh_token`. It is
quarantined: the server migrates it only after refreshing it, fetching `/me`
and proving that `/me.id` exactly matches the active receiver username. A
mismatch never becomes a fallback for the current listener.

OAuth requires a canonical `public_base_url`, for example
`https://display.example`. `redirect_uri` must be the exact same origin with
path `/callback`, no query and no fragment. The browser must also arrive on the
configured public origin. This supports a TLS reverse proxy without trusting
client-controlled `X-Forwarded-*` headers. The session cookie's `Secure` flag is
derived from that canonical public origin.

Register the exact callback in the Spotify application. Do not use a public
origin that forwards directly from the Internet to this appliance.

The reverse proxy is part of the authorization boundary. It **must** preserve
the configured public Host header (`proxy_set_header Host $host` in nginx), not
replace it with a loopback backend Host. The safest proxy exposes only the
phone OAuth routes `/pair/`, `/join`, `/login`, `/callback` and `/connect`, and
denies `/api/` entirely. This matters because Flask cannot distinguish a direct
localhost kiosk connection from a marker-free TCP proxy that presents both a
loopback peer and loopback Host; the latter would otherwise inherit local-kiosk
owner trust.

The tracked LAN HTTPS deployment makes this boundary executable rather than
leaving it as operator convention. Its renderer accepts only a concrete
RFC1918 listen address and a containing RFC1918 client CIDR; the generated site
has no port 80, wildcard or IPv6 listener. The deployment also binds Waitress
to `127.0.0.1`, replaces client-supplied forwarding headers with a fixed HTTPS
marker, clears owner-credential headers, disables access logging so OAuth codes
do not enter request logs, and rejects every route not on the phone allowlist.
The certificate is provisioned separately: DNS-01
issuance credentials do not belong in this repository or nginx configuration.

## Browser request protections

- State-changing requests require an allowed Origin when an Origin is present;
  accepted origins are the direct request origin and the explicitly configured
  public origin.
- Request bodies are globally size-bounded. Route JSON shapes, strings,
  collections, hosts, numeric ranges and floating-point finiteness are checked.
- Rate buckets are finite and endpoint-specific. Continuous kiosk volume and
  brightness gestures have a higher but bounded allowance; administrative
  mutation is stricter.
- Public SSE connections are atomically capped so slow clients cannot occupy all
  Waitress workers. One slot is reserved for the local kiosk, and a reloaded
  kiosk page replaces its own oldest stream. Polling remains the browser fallback.
- Framing and content sniffing are disabled by response headers; the content
  security policy remains compatible with the kiosk's local inline renderer.

## Secrets and persistence

- `config.json` must be mode `0600`; refresh/client/owner tokens are never
  returned by public APIs or logs.
- Durable writes are locked, written to a restrictive temporary file, fsynced
  and atomically replaced. An existing malformed, oversized, wrong-shaped or
  unreadable config is reported as degraded and is never overwritten by an API
  update.
- Runtime state is no-follow, regular-file, size/schema/type checked under
  `/run/spotify-display` and is not trusted as configuration; the old `/tmp`
  path is read only through the same bounds during migration.
- Runtime dependency installation uses `requirements.lock --require-hashes`;
  the optional release-test toolchain has its own `requirements-test.lock`.
  Receiver and bootstrap downloads have pinned checksums.

Configuration health reports only a bounded state such as `valid`, `malformed`
or `unreadable`, not file contents. Repair a corrupt file from the console after
making a byte-for-byte backup.

## Deployment controls

- Never port-forward the Flask/Waitress port from the router.
- Never port-forward 80 or 443, enable UPnP mappings, or point a tunnel at the
  LAN HTTPS listener. DNS-01 validation requires none of those paths.
- Preserve the canonical public Host at the TLS proxy, allowlist only the phone
  OAuth routes, and verify unauthenticated public `/api/auth/status` is denied.
- Prefer an appliance VLAN/firewall that prevents guest and untrusted IoT
  networks from reaching owner routes.
- If remote owner/OAuth access is needed, terminate HTTPS at one deliberately
  configured reverse proxy and allow only that origin.
- Keep the Pi patched, retain mode 0600 on config/backups, and do not put tokens
  in shell history or service command lines.
- Treat local control endpoints as intentional LAN controls, not as evidence
  that every LAN client is trusted with private library data.

## Incident response

If a client secret, owner token or refresh token may have leaked:

1. Remove outside access and preserve relevant redacted journals.
2. Revoke the Spotify grant/application credential as applicable.
3. Rotate the owner token and client secret outside shell history.
4. Disconnect the personalized account and restart the Flask service to clear
   in-memory tokens/caches.
5. Confirm configuration mode/ownership and audit reverse-proxy/router rules.

Diagnostics may contain status, ages, counters, temperatures, load and error
categories. They must never contain bearer/refresh tokens, OAuth codes, Wi-Fi
credentials or private upstream payloads.
