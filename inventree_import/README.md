# InvenTree import, December 2026

This package covers two things:
- **Stock-in:** logging the 22 Nov DigiKey order (#103087767) into InvenTree.
- **New Rev B parts:** creating the parts Rev B still uses as generic symbols, so they can be swapped for `inventree_kicad` parts.

It replaces the 22 Nov package, which was never run.

## Files

| File | What it does |
|---|---|
| `inventree_import.py` | The importer. Dry run by default; `--commit` writes. Safe to re-run. |
| `01_digikey_order_103087767.csv` | The 43 order lines (the battery is skipped: no IPN prefix). Creates the parts, then logs the received stock. Quantities match the DigiKey order export line for line. |
| `02_revb_new_parts.csv` | 12 Rev B parts that weren't in the order: 0402 resistors (including Marshall), C47, C39, U12 and the Keystone 5015 test points. Creates the parts only (qty 0, no stock). |
| `03_anchor_pending.csv` | The two Anchor parts (39nF class-1 0805, 1uF 0603). Fill in the MPN, manufacturer, qty and price once you have them. Rows with no MPN are skipped. |

## What the importer does

**Part names follow your convention:**
- Resistors: `R_18K_0402_1PCT_0W0625`, `R_0R_0603_0W1`.
- Capacitors: `C_0U047_U2J_50V_0805`, `C_100P_NP0_50V_0402`.
- ICs: `AUDIO_AMP_OPA1679_TSSOP14`, `TLV7011DBVR`.
- Connectors: `SIG_CONN_3PIN_JST_SH3_RA_SMD`.

The `inventree_kicad` symbol name comes from the part name, so edit the `name` column first if you want different names.

**Values follow the schematic convention** (1nF, 3.9nF, 0.1uF, 18K, 4.7M), so the KiCad Value field matches your sheets.

**Descriptions follow your InvenTree style,** e.g. "1 nF ±5% 50V Ceramic Capacitor C0G 0603 (1608 Metric)".

**Same spec from two makers becomes one part with two manufacturer parts:**
- `C_0U001_NP0_50V_0603`: Samsung CL10C102JB8NNNC and Murata GRM1885C1H102JA01D.
- `C_0U1_X7R_50V_0603`: KEMET C0603C104K5RACTU and C0603C104K5RAC7411.

**Lookup order:**
1. Existing parts are found by MPN first, then by name.
2. A part found by name gets the new MPN added as an alternate.
3. A different-spec part never gets merged.

**Parameters set on each new part:**
- Value.
- Footprint (needed for 0603/0805 R/C; your plugin defaults to 0402).
- Symbol (for the ICs and test points).
- Package, tolerance, voltage, dielectric and power, if those templates exist.

**Optional columns:**
- `lcsc`: adds an LCSC supplier part.
- `alt1..alt3` (`_mfr`/`_mpn`): add alternate manufacturer parts.

They're blank for now, apart from U12's two alternates. We can fill them tomorrow and re-run. Re-running only adds what's missing.

**Stock** goes in with batch `DK-103087767` and is never logged twice.

**IPN map.** Every run writes `ipn_map_<file>.csv` (MPN, name, IPN, pk, Part URL, Rev B refs). **Send me the two committed maps.** I'll use them to switch the Rev B symbols to the new parts and fill the IPN / InvenTree / Part URL fields.

## Before you run

1. **Back up InvenTree** (on the Pi): `docker compose run --rm inventree-server invoke backup`.
2. **Install the API client** on your PC: `pip install inventree`.
3. **Make an API token:** InvenTree → user settings → API tokens.
4. **Edit the CONFIG block** at the top of `inventree_import.py`:
   - `CATEGORY_FOR_PREFIX`: the exact category paths for 301 / 302 / 307 / 310.
   - `STOCK_LOCATION`: where the DigiKey parts live.
   - `PARAMETERS`: the template names your `inventree_kicad` plugin reads (Settings → Plugins → KiCad: the value, footprint and symbol parameters). Add `--create-templates` to create any missing ones.
   - `LCSC_SUPPLIER`: the name of your LCSC/JLCPCB supplier company.

## Run (PowerShell, from this folder)

```powershell
$env:INVENTREE_API_HOST  = "http://10.0.0.33"
$env:INVENTREE_API_TOKEN = "<your token>"

python inventree_import.py 01_digikey_order_103087767.csv            # dry run: read the plan
python inventree_import.py 01_digikey_order_103087767.csv --commit
python inventree_import.py 02_revb_new_parts.csv                     # dry run
python inventree_import.py 02_revb_new_parts.csv --commit
# later, after buying the Anchor parts and filling in 03:
python inventree_import.py 03_anchor_pending.csv --batch ANCHOR-2026-12 --commit
```

**Read the dry run before committing.** Check three things:
- The categories and next IPNs look right.
- Nothing you already have is about to be created twice. If an existing part has a different name for the same spec, rename the row's `name` to match it.
- No template warnings for Value / Footprint / Symbol.

## Decisions to make (flagged in the CSV notes)

- **Test points (Keystone 5015):** filed under 310 (connectors). Your scheme has no test-point prefix, so use 304 instead if you prefer.
- **Trimmer (TC33X):** filed under 302 (resistors) as `RV_20K_TC33X_0W15`.
- **Line 46:** `KGM21NR71H393KT` (39nF X7R) is general use only, not for Condor C5/C6.
- **IC symbols:**
  - TLV7011 uses `Comparator:TLV7031DBV`. It's not in the stock library under its own name, and the TLV7031 has the same SOT-23-5 pinout (1 OUT, 2 V−, 3 IN+, 4 IN−, 5 V+).
  - OPA1679 uses `Amplifier_Operational:OPA1679`.
  - 74LVC1G14 uses `74xGxx:SN74LVC1G14DBV`.
  - All three are stock KiCad 10 symbols.

## Tested

Run against a mock InvenTree API:
- **Dry run of 01:** plans 41 new parts plus 2 alternates, and 43 stock items.
- **Commit of 01:** created 41 parts, 43 manufacturer parts, 43 supplier parts and 43 stock items.
- **Re-run:** adds nothing.
- **02:** adds 12 parts, plus U12's 2 alternates.

**Not tested against your real server.** Field names follow the `inventree` Python client, but a server version difference could still surface. If a call errors, send me the output.
