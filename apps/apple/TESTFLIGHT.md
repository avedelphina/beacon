# Running and releasing the app (iOS, iPadOS, macOS)

## Once

**Apple developer portal** (developer.apple.com, Certificates, IDs & Profiles)

1. Identifiers: add an App ID with your bundle id. Turn on **Push Notifications**
   and **Time Sensitive Notifications**. Xcode's automatic signing can create the
   ID, but it does not add these. Also **Communication Notifications** and **App
   Groups** with the group `group.<bundle id>`; the notification extension is a
   second App ID, `<bundle id>.notifications`, in the same group. Building with
   `-allowProvisioningUpdates` normally registers these three.
2. Keys: add a key with **Apple Push Notifications service**. The `.p8` file can
   be downloaded once. Note the key id and your team id.

**Beacon**

3. Run Beacon 0.41.0 or later.
4. In `.env`: `ZITADEL_APP_CLIENT_ID` and the four `BEACON_APNS_*` settings (see
   `.env.example`). Beacon must reach `api.push.apple.com:443`, and
   `api.sandbox.push.apple.com:443` for builds run from Xcode.
5. In Zitadel, in Beacon's project, add an application: type **Native**, PKCE,
   redirect URI `<bundle id, lowercased>:/oauth/callback`, user info inside the
   ID token. Its client id is `ZITADEL_APP_CLIENT_ID`.

**This machine and the devices**

6. `cp Config/Local.xcconfig.example Config/Local.xcconfig`, then set
   `DEVELOPMENT_TEAM` and `BEACON_BUNDLE_ID`. The file is gitignored.
7. If Beacon's certificate comes from a private CA, install the root on each
   device and turn on full trust (Settings, General, About, Certificate Trust
   Settings).

Run on your own phone: open `Beacon.xcodeproj`, choose the phone, Run. Such a
build uses Apple's **sandbox** push service; TestFlight builds use production.
The same `.p8` key serves both.

## Mac

The same target builds for macOS 15 or later. It uses the same bundle id, so the
same Zitadel application and APNs key serve it; there is nothing to add in Beacon.

- **Run it:** in Xcode choose **My Mac** and Run. Both targets (Beacon and
  BeaconNotifications) need your team under Signing & Capabilities.
- **Release it** outside the App Store: push a tag, see "Mac releases and updates"
  below. By hand it still works (**Any Mac**, Product, Archive, Distribute App,
  **Developer ID**, Upload), but such a copy never updates itself.
- The icon stays in the menu bar; the Dock shows the app only while it has a
  window. A copy in `/Applications` starts at login once you have logged in
  (turn that off in the menu); a build run from Xcode adds no login item.

## Mac releases and updates

A tag `app-vX.Y.Z` on `main` runs `.github/workflows/mac-release.yml`: tests,
build, Developer ID signing, notarization, then a download and an update feed as
GitHub pre-releases. The installed app checks the feed daily and on **Beacon,
Check for Updates…**, and installs only what is signed with your update key. A
build without a feed and a key, like any other build of these sources, never
checks.

```bash
git tag -a app-v0.9.0 origin/main -m "Beacon for Mac 0.9.0" && git push origin app-v0.9.0
```

The version is the tag's. The build number is the number of commits, so there is
nothing to raise. Anyone can download what is published, and the signature
carries your name, team ID and bundle id.

### Once, before the first release

1. **Profiles** (developer.apple.com, Profiles): two of type **Developer ID**,
   one for your bundle id and one for `<bundle id>.notifications`. Download both.
   The profiles Xcode manages by itself cannot be used here.
2. **Certificate:** in Keychain Access, export **Developer ID Application** with
   its private key as `cert.p12`, with a password.
3. **Notarization key** (App Store Connect, Users and Access, Integrations): a
   team key with the Developer role. Download the `.p8`; note the key ID and the
   issuer ID.
4. **Update key:** build once, then run Sparkle's `generate_keys` (under
   `SourcePackages/artifacts/sparkle/Sparkle/bin/` in the derived data). It keeps
   the private key in your keychain and prints the public one;
   `generate_keys -x sparkle.key` writes the private one to a file. **Keep a
   backup:** without it, installed copies cannot be updated.
5. **GitHub:** in the repository's Settings, Environments, make `mac-release`.
   Under "Deployment branches and tags" allow only the tag pattern `app-v*`.
6. Fill it, from a folder outside the repository that holds the files:

```bash
R=owner/beacon
for v in DEVELOPMENT_TEAM BEACON_BUNDLE_ID SPARKLE_PUBLIC_KEY; do gh variable set $v --env mac-release -R $R; done
base64 -i cert.p12 | gh secret set DEVELOPER_ID_P12 --env mac-release -R $R
gh secret set DEVELOPER_ID_P12_PASSWORD --env mac-release -R $R            # asks for it
base64 -i app.provisionprofile | gh secret set APP_PROFILE --env mac-release -R $R
base64 -i notifications.provisionprofile | gh secret set NOTIFICATIONS_PROFILE --env mac-release -R $R
gh secret set NOTARY_KEY --env mac-release -R $R < AuthKey_XXXXXXXXXX.p8
gh secret set NOTARY_KEY_ID --env mac-release -R $R
gh secret set NOTARY_ISSUER_ID --env mac-release -R $R
gh secret set SPARKLE_PRIVATE_KEY --env mac-release -R $R < sparkle.key
```

Then delete `cert.p12` and `sparkle.key`, once the update key is backed up.

The first copy that updates itself has to be installed by hand: download it from
the release and move it to `/Applications`.

## TestFlight

Needed once: in App Store Connect, **New App** (iOS, your bundle id, any SKU).
The name must be unique in the whole App Store.

Each release: raise `CURRENT_PROJECT_VERSION` (and `MARKETING_VERSION` when it
is a new version) in `Config/Base.xcconfig`. Then in Xcode: Product, Archive,
Distribute App, TestFlight. Or from this folder:

```bash
xcodebuild archive -project Beacon.xcodeproj -scheme Beacon \
  -destination 'generic/platform=iOS' -archivePath build/Beacon.xcarchive \
  -allowProvisioningUpdates
xcodebuild -exportArchive -archivePath build/Beacon.xcarchive \
  -exportOptionsPlist ExportOptions.plist -exportPath build/export \
  -allowProvisioningUpdates
```

**Export compliance.** The app declares `ITSAppUsesNonExemptEncryption = NO`: it
uses only the system's cryptography (HTTPS, and signing and hashing to prove who
is logged in). This is your declaration to Apple; confirm that it holds.

**Testers.** Builds expire after 90 days.

- *Internal* testers are users of your App Store Connect team (up to 100). No
  review.
- *External* testers need only an email invitation, but Apple reviews the build,
  and the reviewer must be able to log in. A private Beacon gives them no way to,
  so expect a refusal unless you offer a demo Beacon and account. **Plan on
  internal testing** for members, or settle this before promising them the app.

## Check on a real device

None of this can be checked in the simulator or in CI.

- [ ] Log in: Face ID is asked, and the device appears under App devices on the
      web page.
- [ ] A CL3 review notification: **Approve** from the locked phone asks to
      unlock, then reports "Approved: …"; the audit shows you, `via` `app`.
- [ ] A CL4 request notification offers only **Review with Face ID…**; answering
      it asks for Face ID and succeeds, with no dialog before it (a request below CL4 still asks to confirm).
- [ ] The same CL4 answer after cancelling Face ID changes nothing.
- [ ] A request its agent replaced after the notification: **Approve** on the old
      notification reports it is already withdrawn.
- [ ] A CL4 request changed by its agent while open on the phone: the answer is
      refused and the screen shows the new plan.
- [ ] A replacing request shows what the old one said; a reported one shows the
      report.
- [ ] A tap on a notification opens that request, from a closed app too.
- [ ] A member account sees only its agents, cards and requests.
- [ ] Revoke the device on the web page: the app returns to login.
- [ ] Add a face or finger in Settings: a CL4 answer is not sent and says to log in again.
- [ ] Turn Beacon's notifications off in the system Settings: the app's Settings says Off; turn them on
      again and a notice arrives without logging in again.
- [ ] Log out: no further notices arrive on that phone.
- [ ] Restart an agent: Beacon's "Would restart…" text shows first.
- [ ] A secret an agent offers: the notification opens its secrets; Reveal asks for Face ID once, shows
      the value, and the host's file is gone.
- [ ] Give an agent a secret, multi-line too: Face ID, then the file is in `beacon-secrets/inbox/`.
- [ ] With a value shown, the app switcher shows a blank card; after returning from another app it is gone.
- [ ] Pause a project from the phone: its agents get the notice; resume it. A "project … is paused"
      notification opens that project.
- [ ] A task that uses tools shows one "Working: …" row that becomes "N steps" and opens; no "⚙️" messages.
- [ ] Chat files: send a photo, a camera shot and a file, the agent reads each; tap a file the agent
      offered, preview and share it; an HTML file can only be shared.
- [ ] Long-press a message to make a card; tap a "#12" an agent wrote; a waiting request shows above its
      chat and approving there works; Discuss on a card opens a chat with only its number.
- [ ] An agent with a name and picture shows both on its chat notification. With **Show message text**
      on, the start of the message is there when unlocked; locked, with Show Previews "When Unlocked",
      only the name and "New message". With it off, "Sent you a message". A tap opens the conversation.
- [ ] With "what Hermes waits on" on, ask the agent in Telegram to do something Hermes holds: a notification
      without the command; **Deny** on it, from a locked phone, refuses it in Telegram too. Ask again: open,
      **Approve once** takes Face ID, the command runs. Answered in Telegram instead, it leaves Requests.
- [ ] Make the agent ask with options in a Beacon chat: buttons appear under it, one tap answers, the agent goes on.
      The same in Telegram: a notification without the question; it opens it; answering asks for Face ID if
      chat was locked; answered in Telegram instead, it leaves Requests.
- [ ] "@" offers your agents; the one named answers under its name and knows what was said; the first
      agent, asked next, knows what the other said.
- [ ] Chats: opening the tab never asks for Face ID and shows no unlock button, the first time after login included; after 15 minutes a chat reopens by itself ("Opening chat…" for a moment); a message to a stopped agent shows "waiting for the
      agent", arrives when it starts, and the answer notifies; the tap opens that conversation.
- [ ] A streamed answer grows on screen; Stop ends a long task; a dangerous command shows Approve and
      Deny and each does what it says.
- [ ] After 15 minutes unused, chat opens again without asking. The app switcher shows nothing of it.
- [ ] Continue another conversation: only your own are listed; the copy remembers; the original is as before.
- [ ] Chats › Elsewhere: Telegram, terminal and other conversations of all your agents, by platform; an
      agent that is away is named under them; one opens to read, and Continue makes the copy.
- [ ] Sounds: choosing a tone plays it; a request, an urgent request and a chat message each arrive with
      the chosen tone, "None" arrives silently, from a locked phone too.
- [ ] The icon's number rises with a new request or chat message while the app is closed, and is right after
      answering or reading.
- [ ] Stuck cards show first on the board, under "Not moving" (Beacon no longer sends a notification about them).
- [ ] Import your own tone; a push plays it with the phone locked (reports say a sound outside the app
      bundle sometimes does not).
- [ ] iPhone: five tabs, no "More"; the gear on Requests opens Settings and closes again.
- [ ] iPad: both orientations, Split View, a hardware keyboard (⌘R, ⌘↩).
- [ ] Agents › Schedules (an operator): failed jobs first, the switch pauses and resumes (the web page
      agrees), Run now asks first and then shows the output.
- [ ] Settings › Appearance: Light and Dark hold whatever the system is; on a Mac the menu bar panel follows.
- [ ] Dark mode is navy, not black, on every tab and in sheets; titles are Oswald; the accent is orange.
- [ ] Dark mode, the largest Dynamic Type size, and VoiceOver on the answer
      buttons and the availability labels.

On a Mac:

- [ ] Log in; **Show message text** and a held command's **Approve once with Touch ID** work.
- [ ] A notification arrives with the window closed, and a click on it opens the window at its subject.
- [ ] Closing the window removes the Dock icon; the menu bar icon stays and counts what waits.
- [ ] The menu: approve and deny a held command, answer a question; a long command offers only
      **Review…**; a request and "conversations have news" open the window.
- [ ] Started at login (the copy in `/Applications`), no window opens.
- [ ] Board: drag a card to another column; onto Blocked it asks why. Esc closes the card.
- [ ] Return sends a chat message; Option-Return makes a new line.
- [ ] Agent pictures show.
