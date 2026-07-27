# Security Policy

## Reporting a vulnerability

Report privately. Do not open a public issue for a vulnerability.

Email the maintainer at the address in the repository metadata with:

- what you found and where (file and line, or an endpoint),
- how to reproduce it,
- what an attacker gets.

Expect an acknowledgement within three working days and an assessment within ten. If a fix is
warranted, we will agree a disclosure date with you. Credit is given unless you ask otherwise.

## Threat model

This system holds spoken conversations of an older adult and gives her family a window into them.
Three things matter more than the rest.

**1. A sentence must not be able to grant access.** The conversation model is a language model
talking to a person who may be confused, coached, or overheard. Identity, device trust, alerting
and deletion are therefore control-plane operations. The model's tool surface contains no tool
that grants access, raises an alert, or deletes data. If you extend the tool surface, keep that
property.

Nothing spoken takes part in the access decision at all. An earlier version matched an identity
phrase server-side, scoring it as an unordered set of words, so a long enough list of ordinary
words was accepted as anybody, across every household in the deployment. That path is deleted
rather than tightened: a sentence a microphone can hear, in a room, spoken by someone who cannot
see who else is present, is not a secret. A device is admitted by a credential this server
generated, and by nothing else.

**2. The caregiver is a privileged reader.** A caregiver can read transcripts. That is the
product, and the older adult is told so out loud, in plain words, with the disclosure versioned so
that a wording change is re-disclosed on the next call. If you change what a caregiver can see,
bump `LUKAS_CONSENT_VERSION` so everyone is asked again.

**3. A device becomes hers because a caregiver made it so.** A caregiver, signed in to the panel,
issues a one-time setup link for a person in their own family and opens it once on the device.
That mints a credential the server generates and stores only as a hash, delivered in an HttpOnly
cookie the page cannot read and rotated on every page load. She is never asked for anything: no
password, no phrase, nothing to remember. An unenrolled device is refused and told, out loud, to
ask its family — it is given no path to become anybody, because any such path would be reachable
by a stranger.

The device row records **which caregiver enrolled it**, so notifying "the right person" about it
is a column rather than a search, at any number of families. The cap
(`LUKAS_MAX_TRUSTED_DEVICES`, default 2) is checked when a link is issued rather than when a
device connects, which leaves nothing to cycle: signing out destroys the credential instead of
parking a row that could be restored past the cap.

Emailed approval remains for anomalies, not for entry. Its links open a confirmation page and the
decision is a POST from it, so a mail scanner or a link preview that fetches the link changes
nothing.

## What is out of scope

- Denial of service against your own deployment.
- Findings that require an attacker to already hold the admin token or the server's filesystem.
- The absence of a telephone leg. There is none by design; see the README.

## Deployment expectations

The defaults are safe to run and unsafe to ship as-is. Before exposing an instance:

- Set `LUKAS_ADMIN_TOKEN` and `ADMIN_SESSION_SECRET` to real random values. The control plane now
  refuses to start when `ADMIN_SESSION_SECRET` is unset, and the admin-token routes return 503
  when `LUKAS_ADMIN_TOKEN` is unset.
- Terminate TLS in front of both services. The microphone requires a secure context, and the
  approval links travel by email.
- Set `LUKAS_SERVICE_TOKEN` to a real random value. The control plane refuses to start without
  it, and the voice service presents it on every internal call.
- Keep the control plane off the public internet except for the panel and the approval routes.
  This is now defence in depth rather than the defence: every route is classified in code as
  public, caregiver-session or service-to-service, an unclassified route is refused, and the
  interactive docs and schema are not served.
- Back up all three stores and run a restore drill. A backup nobody has restored is a hypothesis.
- Decide your retention window deliberately (`LUKAS_RETENTION_DAYS`) and tell your users what it
  is, including that encrypted backups outlive an erase until they age out.

## Known limitations we do not hide

- The alert path uses a model to read each utterance in context. It is measured (recall 0.917,
  precision 1.000 on 26 labelled utterances) and it is not perfect; one published miss is a
  stomach that has hurt since the previous day, which it reads as ongoing rather than acute. A
  keyword list remains as a fallback for when the judge cannot run.
- Memory extraction is done by a model. It is the one place where a model decides what is written
  about a person. `do_not_store` is honored deterministically outside the model.
- Erasure removes data from the live system. Encrypted backups persist for their rotation window.
- The caregiver panel loads its stylesheet from a CDN and sets no Content-Security-Policy. A CDN
  compromise would reach every panel session. Not yet fixed; tracked.
- The device-anomaly check asks a third-party service (`ip-api.com`) which country an address is
  in, so a device calling from somewhere it has never called from before can be reported to the
  caregiver. That sends the caller's IP address to a company neither you nor she has a
  relationship with, during her call. It is what tells a family that somebody else is using her
  device, so it is not free to remove -- but it is a data flow, and you should know it is there
  before you deploy. Unset the lookup to disable it; the anomaly check then reports nothing rather
  than guessing.
- Rate limiting and the device-credential failure counter both key on the caller's address. That
  address is now taken from the last hop your own proxy wrote (`VOICE_TRUSTED_PROXY_HOPS`, default
  1), not from the first entry of `X-Forwarded-For`, which the client chooses. Set it to the number
  of proxies you actually run: too high and a client can write the value again.

  This was worse than it was previously described here. Reading the client's own entry meant a
  stranger could file failures under somebody else's address, and the failure counter was consulted
  *before* the credential was checked -- so ten unauthenticated connections naming her address
  refused her real device, repeatably. The description said the flaw cost the operator money rather
  than the user's privacy; it cost the user the only interface she has, which for a blind user with
  no error message to read is the more serious of the two. The counter no longer refuses anyone: it
  records.
- The distress judge receives the caller's transcript without delimiter fencing. A spoken sequence
  imitating its expected output could steer the verdict, and the dangerous direction is silent
  suppression of a real alert. The keyword fallback runs only when the judge errors, not when it
  answers "no".
