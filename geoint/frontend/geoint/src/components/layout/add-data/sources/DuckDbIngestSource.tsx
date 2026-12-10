/**
 * "Add Data -> Databases -> DuckDB -> Ingest Data": walks a chosen Data Store folder
 * and writes new rows into this deployment's single master DuckDB file
 * (data/db/geoint_master.duckdb) --
 * see the backend ingestion module for the actual scanning/schema logic.
 *
 * Unlike the other Add Data sources, this doesn't add a map layer (there's
 * nothing to render -- it's a data-management action), so it doesn't use the
 * `useAddDataSource`/`AddDataSourceForm` submit machinery those all share;
 * it only reaches into the shared shell for `closeDialog`.
 */
import { Button, Label, Select } from "@geoint/ui";
import { CheckCircle2, ChevronRight, FolderOpen, Loader2, RotateCcw } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  browseDuckDbIngestNas,
  fetchDuckDbIngestJob,
  fetchDuckDbIngestStatus,
  startDuckDbIngest,
  type DuckDbIngestJob,
  type DuckDbIngestStatus,
  type IngestDataset,
} from "../../../../lib/duckdb-ingest-client";
import { useAddDataShell } from "../context";

const DATASETS: readonly IngestDataset[] = ["mosaics", "annotations"];
const POLL_INTERVAL_MS = 1200;

export function DuckDbIngestSource() {
  const { t } = useTranslation();
  const shell = useAddDataShell();

  const [status, setStatus] = useState<DuckDbIngestStatus | null>(null);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [dataset, setDataset] = useState<IngestDataset>("mosaics");
  const [currentPath, setCurrentPath] = useState("");
  const [directories, setDirectories] = useState<string[]>([]);
  const [browseError, setBrowseError] = useState<string | null>(null);
  const [browsing, setBrowsing] = useState(false);
  const [dryRun, setDryRun] = useState(true);
  const [job, setJob] = useState<DuckDbIngestJob | null>(null);
  const [starting, setStarting] = useState(false);
  const logRef = useRef<HTMLDivElement | null>(null);

  // Guards a browse/status fetch in flight when the dataset changes mid-request.
  const requestRef = useRef(0);
  const pollTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    let cancelled = false;
    fetchDuckDbIngestStatus()
      .then((s) => {
        if (cancelled) return;
        setStatus(s);
      })
      .catch((err: unknown) => {
        if (!cancelled) setStatusError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // Fixed-root datasets (currently `annotations`) don't let the user browse
  // at all -- they always ingest from their configured default path, so
  // there's nothing to fetch a directory listing for.
  const datasetInfo = status?.datasets[dataset];
  const fixedRoot = datasetInfo?.fixed_root ?? false;

  // When the dataset changes, snap `currentPath` to that dataset's own
  // default root (non-empty only for `annotations` today) instead of
  // carrying over whatever path was being browsed for the previous dataset.
  useEffect(() => {
    setCurrentPath(datasetInfo?.default_root ?? "");
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only react to
    // the dataset switch itself, not every datasetInfo object identity change.
  }, [dataset]);

  useEffect(() => {
    if (fixedRoot) {
      setDirectories([]);
      setBrowseError(null);
      setBrowsing(false);
      return;
    }
    const token = ++requestRef.current;
    setBrowsing(true);
    setBrowseError(null);
    browseDuckDbIngestNas(currentPath, dataset)
      .then((result) => {
        if (requestRef.current !== token) return;
        setDirectories(result.directories);
      })
      .catch((err: unknown) => {
        if (requestRef.current !== token) return;
        setBrowseError(err instanceof Error ? err.message : String(err));
        setDirectories([]);
      })
      .finally(() => {
        if (requestRef.current === token) setBrowsing(false);
      });
  }, [currentPath, dataset, fixedRoot]);

  useEffect(
    () => () => {
      if (pollTimerRef.current) clearTimeout(pollTimerRef.current);
    },
    [],
  );

  // Keep the live log scrolled to its latest line as new progress messages
  // arrive from each poll.
  useEffect(() => {
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [job?.messages.length]);

  const pollJob = (jobId: string) => {
    fetchDuckDbIngestJob(jobId)
      .then((next) => {
        setJob(next);
        if (next.status === "running") {
          pollTimerRef.current = setTimeout(() => pollJob(jobId), POLL_INTERVAL_MS);
        }
      })
      .catch((err: unknown) => {
        setJob({
          id: jobId,
          dataset,
          status: "failed",
          messages: [],
          result: null,
          error: err instanceof Error ? err.message : String(err),
        });
      });
  };

  const handleStart = async () => {
    setStarting(true);
    setJob(null);
    try {
      const { id } = await startDuckDbIngest(dataset, currentPath, dryRun);
      pollJob(id);
    } catch (err) {
      setJob({
        id: "",
        dataset,
        status: "failed",
        messages: [],
        result: null,
        error: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setStarting(false);
    }
  };

  const goUp = () => {
    const parts = currentPath.split("/").filter(Boolean);
    parts.pop();
    setCurrentPath(parts.join("/"));
  };

  const running = job?.status === "running";
  const nasAvailable = datasetInfo?.nas_mount_available ?? false;
  const disabled = starting || running || !status?.available || !nasAvailable;

  return (
    <div className="flex flex-col gap-4 text-sm">
      {statusError ? (
        <p className="text-destructive">{t("addData.duckdbIngest.statusUnavailable", { error: statusError })}</p>
      ) : status && !status.available ? (
        <p className="text-muted-foreground">{t("addData.duckdbIngest.moduleUnavailable")}</p>
      ) : status && !nasAvailable ? (
        <p className="text-muted-foreground">
          {t("addData.duckdbIngest.nasUnavailable", { path: datasetInfo?.nas_mount ?? "" })}
        </p>
      ) : null}

      <div className="flex flex-col gap-1.5">
        <Label>{t("addData.duckdbIngest.datasetLabel")}</Label>
        <Select
          value={dataset}
          onChange={(e) => setDataset(e.target.value as IngestDataset)}
          disabled={disabled}
        >
          {DATASETS.map((d) => (
            <option key={d} value={d}>
              {t(`addData.duckdbIngest.dataset.${d}`)}
            </option>
          ))}
        </Select>
        <p className="text-xs text-muted-foreground">{t(`addData.duckdbIngest.dataset.${dataset}Hint`)}</p>
      </div>

      <div className="flex flex-col gap-1.5">
        <div className="flex items-center justify-between gap-2">
          <Label className="flex items-center gap-1.5">
            <FolderOpen className="h-3.5 w-3.5" />
            {t("addData.duckdbIngest.rootFolderLabel")}
          </Label>
          {fixedRoot ? null : (
            <Button type="button" variant="ghost" size="sm" onClick={goUp} disabled={!currentPath || browsing}>
              {t("addData.duckdbIngest.up")}
            </Button>
          )}
        </div>
        {fixedRoot ? (
          // This dataset always ingests from its own fixed Data Store path -- rather
          // than exposing the raw server-side path (an internal detail, and
          // not something the user picked or can change here), just confirm
          // the folder resolved successfully. The full path is still there
          // for anyone who needs it, in the title attribute.
          <div
            className="flex items-center gap-1.5 rounded border bg-muted/40 px-2 py-1.5 text-xs text-muted-foreground"
            title={`/${currentPath}`}
          >
            <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-600" />
            {t("addData.duckdbIngest.folderLoaded")}
          </div>
        ) : (
          <div className="rounded border bg-muted/40 px-2 py-1.5 font-mono text-xs">
            /{currentPath || t("addData.duckdbIngest.nasRoot")}
          </div>
        )}
        {fixedRoot ? null : (
          <div className="max-h-48 overflow-y-auto rounded border">
            {browsing ? (
              <div className="flex items-center gap-2 p-2 text-muted-foreground">
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                {t("addData.duckdbIngest.loadingFolders")}
              </div>
            ) : browseError ? (
              <p className="p-2 text-destructive">{browseError}</p>
            ) : directories.length === 0 ? (
              <p className="p-2 text-muted-foreground">{t("addData.duckdbIngest.noSubfolders")}</p>
            ) : (
              directories.map((dir) => (
                <button
                  key={dir}
                  type="button"
                  className="flex w-full items-center justify-between gap-2 px-2 py-1.5 text-start hover:bg-accent"
                  onClick={() => setCurrentPath(currentPath ? `${currentPath}/${dir}` : dir)}
                >
                  <span className="truncate">{dir}</span>
                  <ChevronRight className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
                </button>
              ))
            )}
          </div>
        )}
      </div>

      <label className="flex items-center gap-2">
        <input type="checkbox" checked={dryRun} onChange={(e) => setDryRun(e.target.checked)} disabled={disabled} />
        {t("addData.duckdbIngest.dryRun")}
      </label>

      <Button type="button" onClick={handleStart} disabled={disabled}>
        {starting || running ? (
          <Loader2 className="me-1.5 h-3.5 w-3.5 animate-spin" />
        ) : (
          <RotateCcw className="me-1.5 h-3.5 w-3.5" />
        )}
        {dryRun ? t("addData.duckdbIngest.startDryRun") : t("addData.duckdbIngest.start")}
      </Button>

      {job ? (
        <div className="flex flex-col gap-1 rounded border p-2 text-xs">
          {job.status === "running" ? (
            <p className="flex items-center gap-1.5 text-muted-foreground">
              <Loader2 className="h-3 w-3 animate-spin" />
              {t("addData.duckdbIngest.runningCount", { count: job.messages.length })}
            </p>
          ) : null}
          {job.messages.length > 0 ? (
            <div
              ref={logRef}
              className="max-h-32 overflow-y-auto rounded bg-muted/40 p-1.5 font-mono text-[11px] leading-tight text-muted-foreground"
            >
              {job.messages.map((line, i) => (
                <div key={i} className="whitespace-pre-wrap">
                  {line}
                </div>
              ))}
            </div>
          ) : null}
          {job.status === "failed" ? (
            <p className="text-destructive">{job.error ?? t("addData.duckdbIngest.failed")}</p>
          ) : job.result ? (
            <>
              <p className="font-medium text-foreground">{job.result.summary}</p>
              {job.result.errors.length > 0 ? (
                <details>
                  <summary className="cursor-pointer text-muted-foreground">
                    {t("addData.duckdbIngest.errorsCount", { count: job.result.errors.length })}
                  </summary>
                  <ul className="mt-1 list-disc ps-4">
                    {job.result.errors.slice(0, 20).map((err, i) => (
                      <li key={i} className="text-muted-foreground">
                        {err}
                      </li>
                    ))}
                  </ul>
                </details>
              ) : null}
            </>
          ) : null}
        </div>
      ) : null}

      <div className="flex justify-end">
        <Button type="button" variant="ghost" onClick={shell.closeDialog}>
          {t("common.close")}
        </Button>
      </div>
    </div>
  );
}
