# Face ID sign-in (passkeys) and a more app-like iPhone experience

## Why
Signing in on the iPhone means typing an email, a password and often a 2FA code, and the
session ends after 30 minutes idle. The owner wants opening Spendable on the phone to feel
like opening an app: look at the phone and you're in. Security stays a top priority.

## Decided with the owner
- Face ID is done with **passkeys** (WebAuthn): on iPhone, Safari and home-screen apps
  unlock a passkey with Face ID. Passkeys sync through iCloud Keychain to the user's Mac and iPad.
- **Face ID each time**: the 30-minute idle and 12-hour absolute session limits stay as they are.
- A passkey sign-in is complete on its own (it replaces email, password and the 2FA code).
  A passkey is two factors (device + biometric) and can't be phished.
- Password + 2FA keeps working as the fallback.

## Goals
- Account page: "Add Face ID / passkey". Asks for the current password first (so a stolen
  session can't quietly add a permanent way in), then Face ID. Name it, see added and last
  used, remove it.
- Sign-in page: a large "Sign in with Face ID" button (wording "passkey" off Apple devices),
  and the passkey offered in the iPhone keyboard bar when the Email field is tapped.
- Admins see each user's passkeys and can remove them. Add, use, removal and failures are audited.
- One-time hint in iPhone Safari (not installed) on how to add Spendable to the Home Screen.

## Non-goals
- Longer sessions or "remember this device".
- Native iOS app. Passwordless accounts (a password is still set for every user).

## Constraints
- Works only at the HTTPS address in `FT_BASE_URL` (passkeys are bound to that domain), and
  on `localhost` for development. Not via a LAN IP.
- Strict CSP: all script in static files; no inline script.
- All stored passkey data encrypted; lookups by blind index. Key rotation re-indexes them.
- Challenges are single-use, server-side, expire after 5 minutes. Sign-in is rate-limited
  and respects account lockout and disabled accounts.

## Approaches
1. **Passkeys / WebAuthn (chosen).** The standard way websites use Face ID; phishing-resistant.
2. Long-lived "remember this iPhone" cookie with a Face-ID-looking lock screen: rejected, the
   web can't call Face ID for a local unlock, so it would only be a cosmetic lock.
3. Native wrapper app: rejected, needs an Apple developer account and App Store/TestFlight upkeep.

## Builder's calls
- Library: `webauthn` (py_webauthn). Resident (discoverable) credentials, user verification required.
- User handle: keyed hash of the user id, so no extra user column and no id leaks to the authenticator.
