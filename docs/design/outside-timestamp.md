# Outside timestamp for all records

## Why

Each record is sealed on its own, with a key kept on the same computer. Someone who controls that computer can
rewrite a record and seal it again, or delete one, and the record check still says `VERIFIED`.

## How it works

1. `curie-audit-plane checkpoint` lists every record and every access log: its ID, how many events it has, and the
   hash of its last event. It turns the list into one fingerprint. Each checkpoint also names the one before it.
2. It asks a timestamp service to sign that fingerprint with the time (RFC 3161). **Only the 32-byte fingerprint and a
   random number are sent.** No IDs, text, counts or names.
3. The signed receipt is checked, then saved with the list in `data/checkpoints/`.
4. `curie-audit-plane verify-checkpoints` compares today's records with every checkpoint.

Records can still grow: a waiting record that later gets a decision passes, because its earlier events are unchanged.

## What it catches

| Change | Result |
|---|---|
| A record rewritten and sealed again with the real key | `TAMPERED` |
| A record or access log deleted or cut short | `TAMPERED` |
| A saved checkpoint edited, removed from the middle, or stamped by another service | `TAMPERED` |
| The newest checkpoints deleted with the records they cover | Caught only with `--copies` |

## What it does not do

- Changes made before the next checkpoint are not caught. More frequent checkpoints make that window smaller.
- **Copies must be kept somewhere else.** A timestamp service does not keep a list, so deleting the newest checkpoints
  along with their records leaves no trace on this computer. `verify-checkpoints --copies FOLDER` compares with copies.
- It proves a record existed at a time and has not changed since. It does not prove the record was true.
- The service's root certificate must come from the service, not from this computer, when someone else checks.
- The transaction table's status column is outside the hash chain, so it is not covered.

## Settings

Off until both are set. No service has been chosen, and nothing has been sent to one.

- `CAP_TIMESTAMP_URL`: the service. It must use HTTPS, unless it is on this computer.
- `CAP_TIMESTAMP_CA_FILE`: the service's root certificate.

Needs OpenSSL 3 or newer on the path. Tests run a throwaway service on 127.0.0.1 (`tests/timestamp_service.py`).

## Before using a real service

The owner chooses the service, reads its terms, decides how often to run, and picks where copies go.
