# Annotation tools

| Tool | Where it runs | What it does |
|---|---|---|
| `build_annotation_duckdb.py` | **any machine that can see the annotation folder** (Windows, Linux, Mac) | Reads the annotation tree and writes ONE portable DuckDB file. Never touches GeoInt. |
| `migrate_annotation_duckdb.py` | the GeoInt server | Merges that file into the master database (dry-run by default). See `docs/ANNOTATION_MIGRATION.md`. |

## Running the exporter on another machine
Needs Python 3.8 or newer. Tested on Python 3.8 to 3.12 with DuckDB 1.0.0 to 1.5.6.

```bat
py -m pip install "duckdb==1.5.6" tqdm
```
Install **DuckDB 1.5.6** (the GeoInt server's version): a file written by a newer DuckDB may not open on the server. `tqdm` only adds a progress bar.

**Where each pair is read from.** For every place/date pair the exporter uses the **unzipped folder when it exists** and reads the **zip only when
there is no folder** (or when the folder is empty / has no annotation JSON). Give it every location you have: repeat `--root`.

1. Quick trial (20 pairs, a few seconds):
   ```bat
   py build_annotation_duckdb.py --root "E:\Annotae_dataset\annotations_unzipped" --output "E:\Annotae_dataset\trial.duckdb" --limit 20 --overwrite
   ```
2. Full run. If you only have the unzipped folder:
   ```bat
   py build_annotation_duckdb.py --root "E:\Annotae_dataset\annotations_unzipped" --output "E:\Annotae_dataset\annotations_export.duckdb" --workers 6 --report "E:\Annotae_dataset\annotations_issues.json"
   ```
   If you also have the zipped folder (used for any pair that is not unzipped), add it as a second `--root`:
   ```bat
   py build_annotation_duckdb.py --root "E:\Annotae_dataset\annotations_unzipped" --root "E:\Annotae_dataset\annotations" --output "E:\Annotae_dataset\annotations_export.duckdb" --workers 6 --report "E:\Annotae_dataset\annotations_issues.json"
   ```
   Each `--root` is a folder that contains one folder per place; each place folder holds unzipped pair folders (`Name_DD-MM-YYYY_DD-MM-YYYY\past, present, json ...`) and/or `.zip` files.
   Zips are read in memory (nothing is extracted); about 10 pairs per second, longer on a slow network share. Use `--overwrite` only to redo a run.
   The summary lists `zip_ignored_unzipped_exists` (a zip skipped because its folder exists) and `fell_back_to_zip` (folder unusable, zip used).
3. Read the summary it prints. `error` lines mean something could not be read (a corrupt zip, invalid JSON, a name without two dates); the list is also in `annotations_issues.json`. Fix or re-upload those files and run again if you can; otherwise just send the report along.
4. Send back: `annotations_export.duckdb`, `annotations_export.duckdb.sha256` and `annotations_issues.json`. On the server, check the copy with `sha256sum -c annotations_export.duckdb.sha256`.

Notes
* Do not open the output in another program while it runs; it is built as `<name>.partial` and renamed when finished and verified, so a stopped run leaves nothing half-written.
* Windows paths longer than 260 characters need long paths enabled (`LongPathsEnabled`); files it cannot open are reported as `unreadable_source`, not silently skipped.
* Pairs named with a browser suffix (`... (1).zip`) are read normally; when two copies of the same pair exist, both are kept and the one with the most polygons is used.
