# Radiance and other sets Riftcodex doesn't list (decided 2026-11-28)

## The problem

Radiance (RAD) went on sale 2026-10-23, but a month later the Riftcodex API, where the catalog comes from, still didn't list it. On 2026-11-28 Riftcodex also started answering scripts with a Cloudflare "Just a moment" check (HTTP 403, header `cf-mitigated: challenge`). A browser passes the check by running Cloudflare's JavaScript; `update` can't, and we don't try to get round it.

## What we did

`catalog/supplement.py` takes the sets in `SUPPLEMENT_SETS` (only `RAD` for now) from **RiftHunt** (`https://api.rifthunt.com/bulk/cards`, free, no key, data from Riot's card gallery), and only while Riftcodex lacks them.

- `fetch` (and so `update`) downloads Riftcodex as before, then RiftHunt's whole catalogue (about 2 MB), saved unchanged as `supplement.json` in the same raw folder, with its sha256 in `manifest.json`.
- `update --source supplement` (or `fetch --keep-riftcodex`) doesn't ask Riftcodex: it copies the newest raw folder's `cards.json` / `sets.json` byte for byte into a new folder (`copied_from` in the manifest) and downloads only RiftHunt. Use it while Riftcodex is unreachable.
- `validate` turns RiftHunt's records for those sets into Riftcodex-shaped ones (`to_riftcodex_card`) and runs every usual check on them; a validation error names "from RiftHunt's supplement.json". It prints a warning saying how many cards came from RiftHunt.
- **Ids:** a Riftcodex card id is a database id (`6a56ab96ff602fd324f47618`) nobody can predict, so a supplement card's `id` is its printed code, the `riftbound_id` Riftcodex will give it (`rad-001-167`, `rad-168*-167`, `rad-r01`).
- RiftHunt's fields were checked against Riftcodex on Vendetta: the same printed codes, TCGplayer ids, image addresses and flags. Differences we handle: no rules text (runes) becomes Riftcodex's `[NO TEXT]`; 16 Radiance printings without an artist get `""` (the card page then hides the Artist row).
- Result on 2026-11-28: 252 Radiance printings, 1,572 cards in all.

Other sources looked at: OpenRift (`https://openrift.app/api/v1/catalog`, free, but a different shape: cards plus printings per finish and language) and BoundRift. RiftHunt was chosen because its records are nearly Riftcodex's.

## When Riftcodex lists Radiance (not built yet)

The next `update` then takes Radiance from Riftcodex, whose ids are different. Collections, scans, imports and trades that hold `rad-…` ids would point at cards no longer in the catalog (`collection` reports them as missing). Before running that update, someone has to add a one-time step that renames those ids in `collection.db`: for each stored id starting `rad-`, the Riftcodex card with that `riftbound_id` (it was unique in RiftHunt's Radiance data). It has to cover every table holding card ids (`collection_entries`, `scan_cards`, `import_cards`, `trade_request_items`) in one transaction, with a `backup` first. Until then, if Riftcodex adds Radiance, keep building from the last raw folder with `build --raw DIR`.
