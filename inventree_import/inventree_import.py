#!/usr/bin/env python3
"""
Create missing parts in InvenTree, add manufacturer alternates and suppliers, and log received stock,
from an import CSV (01_digikey_order_103087767.csv, 02_revb_new_parts.csv).

    pip install inventree
    export INVENTREE_API_HOST=http://10.0.0.33          # your server, as in the Part URL fields
    export INVENTREE_API_TOKEN=<token from your user settings>

    python3 inventree_import.py 01_digikey_order_103087767.csv            # dry run (default): changes nothing
    python3 inventree_import.py 01_digikey_order_103087767.csv --commit   # do it

Per CSV row:
  1. Skips rows with no MPN or no IPN prefix, and says why.
  2. Finds the part: first by MPN (an existing ManufacturerPart), then by part name (the `name` column,
     e.g. R_18K_0402_1PCT_0W0625). A part found by name with a different MPN gets this MPN added as
     another ManufacturerPart, so same-spec parts from two makers become one part with alternates.
  3. If missing: creates the Part (name from the CSV, IPN = next free number for the prefix, in the
     category for that prefix) with its parameters (Value, Footprint, Symbol, ...).
  4. Adds the ManufacturerPart, any alternates (alt1..alt3 columns), and the SupplierPart(s):
     the order supplier (DigiKey SKU + price) and LCSC if the `lcsc` column has a C-number.
  5. If qty > 0, adds a StockItem in STOCK_LOCATION with batch = BATCH (or --batch). A stock item
     with the same part, batch and supplier part is never added twice, so re-running is safe.
  6. Writes ipn_map_<csv name>.csv: mpn, name, IPN, InvenTree pk, Part URL and Rev B refs for every row.
     Send that file back so the schematic symbols can be switched to the InvenTree parts.

Edit the CONFIG block to match your server before the first run.
"""
import argparse, csv, os, re, sys

# ------------------------------- CONFIG ---------------------------------------
# Category for each IPN prefix: the full path as InvenTree shows it (e.g. "Electronics/Capacitors").
# The script looks it up by pathstring, then by name.
CATEGORY_FOR_PREFIX = {
    "301": "Capacitors/Ceramic Capacitors",
    "302": "Resistors",
    "307": "Integrated Circuits",
    "310": "Connectors",
}
IPN_FALLBACK_FORMAT = "{prefix}-{num:04d}"     # only used if no part with that prefix exists yet
STOCK_LOCATION = "Home"                        # pathstring or name of an existing location
BATCH = "DK-103087767"                         # default batch for stock; override with --batch
CURRENCY = "USD"
LCSC_SUPPLIER = "LCSC"                         # supplier company name used for C-numbers (e.g. "LCSC" or "JLCPCB")
PART_URL = "{host}/web/part/{pk}/"             # how the Part URL field is built in ipn_map
# CSV column -> parameter template name. Match these to your inventree_kicad plugin settings
# (Settings > Plugins > KiCad: value / footprint / symbol parameter). Missing templates are
# skipped with a warning unless you pass --create-templates.
PARAMETERS = {
    "value": "Value",
    "kicad_footprint": "Footprint",
    "kicad_symbol": "Symbol Name",
    #"package": "Package",
    #"tolerance": "Tolerance",
    #"voltage": "Voltage Rating",
    #"dielectric": "Dielectric",
    #"power": "Power Rating",
}
# CSV manufacturer/supplier name -> the company name already in your InvenTree, when they differ.
# Unlisted names are matched exactly (case-insensitive), then ignoring punctuation ("Digi-Key" =
# "DigiKey"), then by first word ("Murata" finds "Murata Electronics"); the plan prints every
# such match so you can check it.
COMPANY_ALIASES = {
    "Murata": "Murata Electronics",
    "Vishay Dale": "Vishay",
    "KYOCERA AVX": "Kyocera",
}
# ------------------------------------------------------------------------------




def die(msg):
    print("ERROR:", msg); sys.exit(1)


class ParamAPI:
    """Part parameters over plain REST. Newer servers moved them to a generic Parameter model
    (/api/parameter/, model_type + model_id); older ones use /api/part/parameter/ (part = pk).
    The right endpoint and field names are read from the server with an OPTIONS request."""

    def __init__(self, host, token):
        import requests
        self.s = requests.Session()
        self.s.headers.update({"Authorization": f"Token {token}", "Accept": "application/json"})
        self.api = host.rstrip("/") + "/api/"
        self.ok, self.base, self.extra, self.tmpl_extra = False, None, {}, {}
        for base in ("parameter/", "part/parameter/"):
            try:
                rp = self.s.options(self.api + base, timeout=15)
                rt = self.s.options(self.api + base + "template/", timeout=15)
            except Exception as e:
                print(f"! parameter endpoint check failed: {e}"); continue
            if rp.status_code != 200 or rt.status_code != 200:
                continue
            post = rp.json().get("actions", {}).get("POST", {})
            tpost = rt.json().get("actions", {}).get("POST", {})
            if "part" in post:
                self.mode = "part"
            elif "model_type" in post and "model_id" in post:
                mt = self.part_model_type(post["model_type"])
                if mt is None:
                    print(f"! {base}: can't tell which model_type means Part; choices: "
                          f"{[c.get('value') for c in post['model_type'].get('choices', [])][:12]} - parameters skipped")
                    continue
                self.mode, self.extra = "generic", {"model_type": mt}
                if "model_type" in tpost:
                    tmt = self.part_model_type(tpost["model_type"])
                    if tmt is not None: self.tmpl_extra = {"model_type": tmt}
            else:
                print(f"! {base}: unexpected fields {list(post)[:12]} - parameters skipped"); continue
            self.ok, self.base = True, base
            print(f"parameters via /api/{base} ({self.mode}{', model_type=' + str(self.extra['model_type']) if self.extra else ''})")
            return
        print("! no usable parameter endpoint found - parameters will be skipped. Send Claude this output.")

    @staticmethod
    def part_model_type(field):
        choices = field.get("choices") or []
        for c in choices:
            v, d = str(c.get("value", "")), str(c.get("display_name", ""))
            if v.lower() in ("part", "part.part") or d.strip().lower() == "part":
                return c.get("value")
        if not choices and field.get("type") in ("string", "field"):
            return "part.part"
        return None

    def get_all(self, url):
        out, params = [], {"limit": 500, "offset": 0}
        while True:
            r = self.s.get(self.api + url, params=params, timeout=30); r.raise_for_status()
            j = r.json()
            if isinstance(j, list): return out + j
            out += j.get("results", [])
            if not j.get("next"): return out
            params["offset"] += params["limit"]

    def templates(self):
        want = self.tmpl_extra.get("model_type")
        best = {}
        for t in self.get_all(self.base + "template/"):
            mt = t.get("model_type")
            score = 2 if (want is not None and mt == want) else (1 if mt in (None, "") else 0)
            if score > best.get(t.get("name"), (-1, None))[0]:
                best[t.get("name")] = (score, t["pk"])
        return {k: v[1] for k, v in best.items()}

    def create_template(self, name):
        r = self.s.post(self.api + self.base + "template/", json={"name": name, **self.tmpl_extra}, timeout=30)
        if r.status_code >= 300:
            print(f"    ! template {name} failed: {r.status_code} {r.text[:200]}"); return None
        return r.json()["pk"]

    def create(self, part_pk, template_pk, data):
        body = {"template": template_pk, "data": data}
        body.update({"part": part_pk} if self.mode == "part" else {**self.extra, "model_id": part_pk})
        r = self.s.post(self.api + self.base, json=body, timeout=30)
        return None if r.status_code < 300 else f"{r.status_code} {r.text[:200]}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv")
    ap.add_argument("--commit", action="store_true", help="actually write to InvenTree")
    ap.add_argument("--create-templates", action="store_true", help="create missing parameter templates")
    ap.add_argument("--skip-parameters", action="store_true", help="don't set part parameters")
    ap.add_argument("--batch", default=BATCH, help=f"stock batch code (default {BATCH})")
    args = ap.parse_args()

    import importlib

    def load(name, *candidates, required=True):
        """Find a class in the inventree package; names moved between releases."""
        errors = []
        for mod in candidates:
            try:
                return getattr(importlib.import_module(mod), name)
            except (ImportError, AttributeError) as e:
                errors.append(f"{mod}.{name}: {e}")
        if required:
            die("could not import " + name + " from the inventree package:\n  " + "\n  ".join(errors))
        return None

    try:
        import inventree
    except ImportError as e:
        die(f"the inventree package is not importable by this Python ({sys.executable}): {e}\n"
            f"Install it for this interpreter with:  {sys.executable} -m pip install inventree")
    print(f"inventree package {getattr(inventree, '__version__', '?')} from {os.path.dirname(inventree.__file__)}")

    InvenTreeAPI = load("InvenTreeAPI", "inventree.api")
    Part = load("Part", "inventree.part")
    PartCategory = load("PartCategory", "inventree.part")
    Company = load("Company", "inventree.company")
    ManufacturerPart = load("ManufacturerPart", "inventree.company")
    SupplierPart = load("SupplierPart", "inventree.company")
    SupplierPriceBreak = load("SupplierPriceBreak", "inventree.company", required=False)
    StockItem = load("StockItem", "inventree.stock")
    StockLocation = load("StockLocation", "inventree.stock")
    host, token = os.environ.get("INVENTREE_API_HOST"), os.environ.get("INVENTREE_API_TOKEN")
    if not host or not token:
        die("set INVENTREE_API_HOST and INVENTREE_API_TOKEN")
    host = host.rstrip("/")
    api = InvenTreeAPI(host, token=token)
    dry = not args.commit
    print(f"{'DRY RUN - nothing will be written' if dry else 'COMMIT MODE'} | server {host} | batch {args.batch}\n")

    # ---------- lookups that must exist ----------
    cats = PartCategory.list(api)
    def find_cat(path):
        for c in cats:
            if c.pathstring == path: return c
        hits = [c for c in cats if c.name == path]
        if len(hits) == 1: return hits[0]
        if len(hits) > 1: die(f"category name '{path}' is ambiguous; use the full path in CONFIG")
        return None
    cat_for = {}
    for pfx, path in CATEGORY_FOR_PREFIX.items():
        c = find_cat(path)
        if not c: die(f"category '{path}' (prefix {pfx}) not found; fix CATEGORY_FOR_PREFIX")
        cat_for[pfx] = c
    locs = StockLocation.list(api)
    loc = next((l for l in locs if l.pathstring == STOCK_LOCATION), None) or \
          next((l for l in locs if l.name == STOCK_LOCATION), None)
    if not loc: die(f"stock location '{STOCK_LOCATION}' not found; fix STOCK_LOCATION")

    params = None if args.skip_parameters else ParamAPI(host, token)
    templates = params.templates() if params and params.ok else {}
    companies = Company.list(api)
    planned = set()

    def company(name, *, manufacturer=False, supplier=False):
        name = COMPANY_ALIASES.get(name, name)
        norm = lambda s: re.sub(r"[^a-z0-9]", "", s.lower())
        for c in companies:
            if c.name.lower() == name.lower():
                return c
        same = [c for c in companies if norm(c.name) == norm(name)]     # "Digi-Key" == "DigiKey"
        if len(same) == 1:
            if name.lower() not in planned:
                print(f"  ~ using existing company '{same[0].name}' for '{name}'")
                planned.add(name.lower())
            return same[0]
        # loose match: same first word ("Murata" ~ "Murata Electronics", "TE Connectivity" ~ "TE")
        first = name.lower().split()[0]
        loose = [c for c in companies if c.name.lower().split()[0] == first]
        if len(loose) == 1:
            if name.lower() not in planned:
                print(f"  ~ using existing company '{loose[0].name}' for '{name}' (add to COMPANY_ALIASES if wrong)")
                planned.add(name.lower())
            return loose[0]
        if len(loose) > 1 and name.lower() not in planned:
            print(f"  ! several companies start with '{first}': {[c.name for c in loose]} - set COMPANY_ALIASES")
        if name.lower() not in planned:
            print(f"  + company '{name}' ({'manufacturer' if manufacturer else 'supplier'})")
            planned.add(name.lower())
        if dry: return None
        c = Company.create(api, {"name": name, "is_manufacturer": manufacturer, "is_supplier": supplier,
                                 "currency": CURRENCY})
        companies.append(c); return c

    # ---------- IPN allocation ----------
    ipn_state = {}
    def next_ipn(pfx):
        if pfx not in ipn_state:
            existing = [p.IPN for p in Part.list(api, IPN_regex=f"^{pfx}") if p.IPN and p.IPN.startswith(pfx)]
            pat, nums = None, []
            for ipn in existing:
                m = re.fullmatch(rf"{pfx}(\D*)(\d+)", ipn)
                if m:
                    nums.append(int(m.group(2)))
                    pat = pat or (m.group(1), len(m.group(2)))
            ipn_state[pfx] = [pat, max(nums) if nums else 0]
            if existing and not pat:
                print(f"  ! existing IPNs under {pfx} don't look like '{pfx}<sep><digits>': {existing[:3]} - using fallback format")
        pat, last = ipn_state[pfx]
        ipn_state[pfx][1] = last + 1
        if pat:
            sep, width = pat
            return f"{pfx}{sep}{last + 1:0{width}d}"
        return IPN_FALLBACK_FORMAT.format(prefix=pfx, num=last + 1)

    def find_mp(mpn):
        return [m for m in ManufacturerPart.list(api, search=mpn) if m.MPN.strip().lower() == mpn.lower()]

    rows = list(csv.DictReader(open(args.csv, newline="", encoding="utf-8")))
    created, reused, stocked, skipped, mapping = 0, 0, 0, [], []
    planned_parts = {}            # name -> (IPN) for parts created earlier in this dry run

    for r in rows:
        g = lambda k: (r.get(k) or "").strip()
        mpn, pfx, mfr, name = g("mpn"), g("ipn_prefix"), g("manufacturer"), g("name") or g("mpn")
        qty = int(g("qty") or 0)
        tag = f"[{g('cart_line')}] {name} ({mpn})"
        if not mpn: skipped.append((tag, "no MPN yet")); continue
        if not pfx: skipped.append((tag, "no IPN prefix (" + g("notes") + ")")); continue
        if pfx not in cat_for: skipped.append((tag, f"prefix {pfx} not in CATEGORY_FOR_PREFIX")); continue
        print(tag)

        # ---------- find existing: MPN first, then part name ----------
        part, ipn = None, None
        mps = find_mp(mpn)
        if mps:
            part = Part(api, pk=mps[0].part)
            print(f"  = exists: {part.name} (IPN {part.IPN}) via MPN")
        else:
            same = [p for p in Part.list(api, search=name) if p.name.strip().lower() == name.lower()]
            if same:
                part = same[0]
                print(f"  = exists: {part.name} (IPN {part.IPN}) by name - adding {mfr} {mpn} as a manufacturer part")
            elif name in planned_parts:
                ipn = planned_parts[name]
                print(f"  = same part as an earlier row ({name}, IPN {ipn}) - adding {mfr} {mpn} as an alternate")
        if part: reused += 1; ipn = part.IPN

        # ---------- create part ----------
        if not part and ipn is None:
            ipn = next_ipn(pfx)
            planned_parts[name] = ipn
            print(f"  + part {name}  IPN {ipn}  in '{cat_for[pfx].pathstring}'  - {g('description')}")
            created += 1
            if not dry:
                part = Part.create(api, {
                    "name": name, "IPN": ipn, "description": g("description")[:250],
                    "category": cat_for[pfx].pk, "component": True, "purchaseable": True,
                    "active": True, "keywords": " ".join(x for x in (mpn, g("value"), g("package")) if x),
                    "notes": g("notes")[:1000],
                })
            for col, tname in (PARAMETERS.items() if params and params.ok else ()):
                val = g(col)
                if not val: continue
                tid = templates.get(tname)
                if not tid:
                    if args.create_templates:
                        print(f"    + parameter template '{tname}'")
                        if not dry:
                            tid = params.create_template(tname); templates[tname] = tid
                    else:
                        print(f"    ! no parameter template '{tname}' - skipped (use --create-templates)")
                        continue
                print(f"    + {tname} = {val}")
                if not dry and tid:
                    err = params.create(part.pk, tid, val)
                    if err: print(f"    ! parameter {tname} failed: {err}")
        elif not part and not dry:
            # created by an earlier row in this commit run
            part = [p for p in Part.list(api, search=name) if p.name.strip().lower() == name.lower()][0]

        # ---------- manufacturer parts (main + alternates) ----------
        def ensure_mp(m_name, m_pn, label):
            if not m_pn: return None
            found = find_mp(m_pn)
            if found:
                mine = [x for x in found if part is not None and x.part == part.pk]
                if mine: return mine[0]
                print(f"  ! {m_pn} already belongs to another part (pk {found[0].part}) - not added")
                return None
            m = company(m_name or "Unknown", manufacturer=True)
            print(f"  + {label} {m_name} / {m_pn}")
            if dry: return None
            return ManufacturerPart.create(api, {"part": part.pk, "manufacturer": m.pk, "MPN": m_pn})
        mp = ensure_mp(mfr, mpn, "manufacturer part")
        for i in (1, 2, 3):
            ensure_mp(g(f"alt{i}_mfr"), g(f"alt{i}_mpn"), f"alternate {i}")

        # ---------- supplier parts ----------
        def ensure_sp(sup_name, sku, price):
            s = company(sup_name, supplier=True)
            if part is not None and s is not None:
                hit = [x for x in SupplierPart.list(api, part=part.pk, supplier=s.pk) if not sku or x.SKU == sku]
                if hit: return hit[0]
            print(f"  + supplier part {sup_name} {sku or '(no SKU)'}" + (f" @ {price} {CURRENCY}" if price else ""))
            if dry: return None
            sp = SupplierPart.create(api, {"part": part.pk, "supplier": s.pk, "SKU": sku or mpn,
                                           "manufacturer_part": mp.pk if mp else None})
            if price and SupplierPriceBreak:
                SupplierPriceBreak.create(api, {"part": sp.pk, "quantity": 1, "price": price,
                                                "price_currency": CURRENCY})
            return sp
        sp = ensure_sp(g("supplier"), g("sku"), g("unit_price_usd")) if g("supplier") else None
        if g("lcsc"):
            ensure_sp(LCSC_SUPPLIER, g("lcsc"), "")

        # ---------- stock ----------
        if qty > 0:
            dup = []
            if part is not None:
                dup = [x for x in StockItem.list(api, part=part.pk) if (x.batch or "") == args.batch
                       and (sp is None or getattr(x, "supplier_part", None) in (None, sp.pk))
                       and f"[{g('cart_line')}]" in (x.notes or "")]
            if dup:
                print(f"  = stock already logged for batch {args.batch} ({dup[0].quantity}) - skipped")
            else:
                print(f"  + stock {qty} @ '{loc.pathstring}' batch {args.batch}")
                stocked += 1
                if not dry:
                    StockItem.create(api, {
                        "part": part.pk, "quantity": qty, "location": loc.pk, "batch": args.batch,
                        "supplier_part": sp.pk if sp else None,
                        "purchase_price": g("unit_price_usd") or None, "purchase_price_currency": CURRENCY,
                        "notes": f"[{g('cart_line')}] {g('used_on')}. {g('notes')}".strip(". ")[:1000],
                    })

        pk = part.pk if part is not None else ""
        mapping.append({"mpn": mpn, "name": name, "IPN": (part.IPN if part is not None else ipn) or "",
                        "InvenTree": pk, "Part URL": PART_URL.format(host=host, pk=pk) if pk else "",
                        "revb_refs": g("revb_refs")})

    out = f"ipn_map_{os.path.splitext(os.path.basename(args.csv))[0]}{'_DRYRUN' if dry else ''}.csv"
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["mpn", "name", "IPN", "InvenTree", "Part URL", "revb_refs"])
        w.writeheader(); w.writerows(mapping)

    print(f"\n{'Would create' if dry else 'Created'} {created} parts, reused {reused}, "
          f"{'would log' if dry else 'logged'} {stocked} stock items. Map written to {out}")
    for t, why in skipped: print(f"  skipped {t}: {why}")
    if dry: print("\nDry run only. Re-run with --commit when the plan looks right.")


if __name__ == "__main__":
    main()
