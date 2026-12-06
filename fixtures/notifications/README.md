# Synthetic notification fixtures

Everything in this directory is synthetic. No real device capture, payer, phone
number, operation number, or security code is stored here, and no fixture claims
live provider compatibility. The grammars are this project's own, documented in
`docs/SPEC.md` §5.6.

Layout:

- `yape/v1/` — notification text for the one supported parser version
  (`yape/v1`). Each file is notification `text` only; files end with one
  newline that is a file artifact and is not part of the notification.
- `unknown/` — text that must be rejected explicitly. These files carry an
  amount on purpose: an amount by itself is never evidence of a received
  payment, so none of them may become an observation.

Plin is not present here because v0.1 registers no verified Plin emitter format.
Plin is an interoperable payment channel embedded in different banking
applications, so a Plin grammar is always tied to one allowlisted emitter
application; until such a grammar is verified, the parser registry rejects every
Plin emitter as unsupported (recorded by ingestion as `UNKNOWN_PROVIDER_FORMAT`)
instead of guessing from a display label.
