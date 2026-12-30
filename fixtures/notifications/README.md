# Synthetic notification fixtures

Everything in this directory is synthetic. No real device capture, payer, phone
number, operation number, or security code is stored here, and no fixture claims
live provider compatibility. The grammars are this project's own, documented in
`docs/SPEC.md` §5.6.

Layout:

- `yape/v1/`: notification text for the synthetic `yape/v1` parser. Each file is
  notification `text` only; files end with one newline that is a file artifact
  and is not part of the notification.
- `yape/v2/` and `plin/bbva-v1/`: the wording that other public projects report,
  with an invented payer, amount, and security code.
- `unknown/`: text that must be rejected explicitly. These files carry an
  amount on purpose: an amount by itself is never evidence of a received
  payment, so none of them may become an observation.

Plin is an interoperable payment channel embedded in different banking
applications, so a Plin grammar is always tied to one allowlisted emitter
application. Plin from any bank other than BBVA is rejected as unsupported
(recorded by ingestion as `UNKNOWN_PROVIDER_FORMAT`) instead of being guessed
from a display label.
