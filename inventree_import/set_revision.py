#!/usr/bin/env python3
"""
Set the Revision field to "A" on every part the December import created.

Reads the part pks from the two committed ipn_map files (01 + 02). Part 30 (C_3900P_NP0_50V_0603,
IPN 301-0011) existed before the import, so it is skipped unless you pass --include-existing.

    $env:INVENTREE_API_HOST  = "http://10.0.0.33"
    $env:INVENTREE_API_TOKEN = "<token>"
    python set_revision.py              # dry run: shows what would change
    python set_revision.py --commit     # writes revision = A

Options: --revision B   (another letter)     --include-existing   (also part 30)
Re-running is safe: parts already at the target revision are skipped.
"""
import argparse, csv, os, sys

MAPS = ["ipn_map_01_digikey_order_103087767.csv", "ipn_map_02_revb_new_parts.csv"]
EXISTING_BEFORE_IMPORT = {"30"}      # C_3900P_NP0_50V_0603 (301-0011): not created by the import


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--commit", action="store_true")
    ap.add_argument("--revision", default="A")
    ap.add_argument("--include-existing", action="store_true")
    args = ap.parse_args()

    import requests
    host, token = os.environ.get("INVENTREE_API_HOST"), os.environ.get("INVENTREE_API_TOKEN")
    if not host or not token:
        sys.exit("ERROR: set INVENTREE_API_HOST and INVENTREE_API_TOKEN")
    api = host.rstrip("/") + "/api/part/"
    s = requests.Session()
    s.headers.update({"Authorization": f"Token {token}", "Accept": "application/json"})

    pks = {}
    for m in MAPS:
        if not os.path.exists(m):
            sys.exit(f"ERROR: {m} not found - run this from the folder with the committed ipn_map files")
        for r in csv.DictReader(open(m, newline="", encoding="utf-8")):
            if r["InvenTree"] and (args.include_existing or r["InvenTree"] not in EXISTING_BEFORE_IMPORT):
                pks[r["InvenTree"]] = r["name"]

    print(f"{'COMMIT' if args.commit else 'DRY RUN'} | {len(pks)} parts | revision -> {args.revision}\n")
    changed = skipped = failed = 0
    for pk, name in sorted(pks.items(), key=lambda x: int(x[0])):
        r = s.get(f"{api}{pk}/", timeout=30)
        if r.status_code != 200:
            print(f"  ! {pk} {name}: GET {r.status_code}"); failed += 1; continue
        cur = r.json().get("revision") or ""
        ipn = r.json().get("IPN", "")
        if cur == args.revision:
            skipped += 1; continue
        print(f"  {ipn:9} {name:38} revision '{cur}' -> '{args.revision}'")
        if args.commit:
            p = s.patch(f"{api}{pk}/", json={"revision": args.revision}, timeout=30)
            if p.status_code >= 300:
                print(f"    ! failed: {p.status_code} {p.text[:200]}"); failed += 1; continue
        changed += 1
    print(f"\n{'Changed' if args.commit else 'Would change'} {changed}, already {args.revision}: {skipped}, failed: {failed}")
    if not args.commit: print("Dry run only. Re-run with --commit.")


if __name__ == "__main__":
    main()
