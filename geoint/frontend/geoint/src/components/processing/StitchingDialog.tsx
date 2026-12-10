import { addRasterToMap } from "@geoint/plugins";
import {
  downloadStitchingAsset,
  fetchStitchingStatus,
  pollStitchingTaskUntilDone,
  removeStitchingTask,
  runStitchingTask,
  STITCHING_STATUS_CODE,
  type StitchingStatus,
  type StitchingTaskInfo,
} from "@geoint/processing";
import { useAppStore } from "@geoint/core";
import type { MapController } from "@geoint/map";
import {
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  Input,
  Label,
} from "@geoint/ui";
import { AlertCircle, CheckCircle2, FileUp, Loader2, Play } from "lucide-react";
import { useCallback, useRef, useState, type ReactElement } from "react";
import { useTranslation } from "react-i18next";
import { createAppAPI } from "../../hooks/usePlugins";

interface StitchingDialogProps {
  mapControllerRef: React.RefObject<MapController | null>;
}

const IMAGE_ACCEPT = ".jpg,.jpeg,.png,.tif,.tiff";

/** Overlapping photos this small can't reconstruct a real, useful orthomosaic
 * (not enough features/parallax) -- warn well before the upload rather than
 * let the user wait on a task that will fail. NodeODM's own docs recommend at
 * least a few dozen for anything but a toy test. */
const MIN_RECOMMENDED_IMAGES = 5;

/**
 * Stitch Images dialog: submit a set of overlapping drone/aerial photos to an
 * already-running NodeODM instance (via the sidecar's `/stitching/*` proxy)
 * and add the resulting orthomosaic as a raster layer once processing
 * finishes. Mirrors ChangeDetectionDialog's "thin proxy in front of an
 * external engine" shape -- no reconstruction runs in this app itself.
 */
export function StitchingDialog({ mapControllerRef }: StitchingDialogProps): ReactElement {
  const { t } = useTranslation();
  const open = useAppStore((s) => s.ui.stitchingOpen);
  const setOpen = useAppStore((s) => s.setStitchingOpen);

  const [status, setStatus] = useState<StitchingStatus | null>(null);
  const [checking, setChecking] = useState(false);
  const [images, setImages] = useState<File[]>([]);
  const [taskName, setTaskName] = useState("");
  const [fastOrthophoto, setFastOrthophoto] = useState(true);
  const [running, setRunning] = useState(false);
  const [progress, setProgress] = useState<StitchingTaskInfo | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);

  const abortRef = useRef<AbortController | null>(null);
  const checkGenRef = useRef(0);

  const checkStatus = useCallback(async () => {
    const gen = ++checkGenRef.current;
    setChecking(true);
    setStatus(null);
    try {
      const next = await fetchStitchingStatus();
      if (gen === checkGenRef.current) setStatus(next);
    } catch (err) {
      console.debug("StitchingDialog: status probe failed", err);
      if (gen === checkGenRef.current) {
        setStatus({ available: false, message: t("stitching.status.unavailable") });
      }
    } finally {
      if (gen === checkGenRef.current) setChecking(false);
    }
  }, [t]);

  const handleOpenChange = (next: boolean) => {
    if (!next && running) return; // don't let the dialog close mid-submit
    setOpen(next);
    if (next) {
      setError(null);
      setDone(false);
      setProgress(null);
      void checkStatus();
    } else {
      abortRef.current?.abort();
    }
  };

  const handlePickImages = () => {
    const input = document.createElement("input");
    input.type = "file";
    input.multiple = true;
    input.accept = IMAGE_ACCEPT;
    input.onchange = () => {
      const picked = input.files ? Array.from(input.files) : [];
      if (picked.length) setImages(picked);
    };
    input.click();
  };

  const handleRun = useCallback(async () => {
    if (images.length === 0) {
      setError(t("stitching.error.chooseImages"));
      return;
    }
    setRunning(true);
    setError(null);
    setDone(false);
    setProgress(null);
    const controller = new AbortController();
    abortRef.current = controller;
    let taskUuid: string | null = null;
    try {
      const started = await runStitchingTask(images, {
        name: taskName.trim() || undefined,
        processingOptions: fastOrthophoto
          ? [{ name: "fast-orthophoto", value: true }]
          : undefined,
      });
      taskUuid = started.uuid;
      const finished = await pollStitchingTaskUntilDone(started.uuid, {
        signal: controller.signal,
        onProgress: (info) => setProgress(info),
      });
      if (finished.status.code !== STITCHING_STATUS_CODE.COMPLETED) {
        throw new Error(
          finished.status.errorMessage || finished.error || t("stitching.error.failed"),
        );
      }
      const blob = await downloadStitchingAsset(started.uuid, "orthophoto.tif");
      const name = taskName.trim() || t("stitching.defaultLayerName");
      const file = new File([blob], `${name}.tif`, { type: "image/tiff" });
      await addRasterToMap(createAppAPI(mapControllerRef), file, { name });
      setDone(true);
      // Free the task's storage on the NodeODM host now that the orthomosaic
      // has been fetched and added to the map -- best-effort, never blocks
      // the success the user already sees.
      void removeStitchingTask(started.uuid).catch(() => undefined);
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return;
      setError(err instanceof Error ? err.message : t("stitching.error.failed"));
      if (taskUuid) void removeStitchingTask(taskUuid).catch(() => undefined);
    } finally {
      setRunning(false);
      abortRef.current = null;
    }
  }, [images, taskName, fastOrthophoto, mapControllerRef, t]);

  const progressPct =
    progress?.status.code === STITCHING_STATUS_CODE.RUNNING ? progress.progress : undefined;

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>{t("stitching.title")}</DialogTitle>
          <DialogDescription>{t("stitching.description")}</DialogDescription>
        </DialogHeader>

        <div className="space-y-4">
          {checking ? (
            <p className="flex items-center gap-2 text-sm text-muted-foreground">
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
              {t("stitching.status.checking")}
            </p>
          ) : status && !status.available ? (
            <p className="flex items-center gap-2 text-sm text-destructive">
              <AlertCircle className="h-3.5 w-3.5 shrink-0" />
              {status.message}
            </p>
          ) : status?.available ? (
            <p className="text-xs text-muted-foreground">
              {t("stitching.status.ready", {
                engine: status.engine ?? "ODM",
                version: status.engine_version ?? "",
              })}
            </p>
          ) : null}

          <div className="space-y-1.5">
            <Label>{t("stitching.imagesLabel")}</Label>
            <div className="flex flex-wrap items-center gap-2">
              <Button
                type="button"
                variant="outline"
                onClick={handlePickImages}
                disabled={running}
              >
                <FileUp className="me-2 h-3.5 w-3.5" />
                {t("stitching.chooseImages")}
              </Button>
              <span className="text-xs text-muted-foreground">
                {images.length > 0
                  ? t("stitching.imagesChosen", { count: images.length })
                  : t("stitching.noImagesChosen")}
              </span>
            </div>
            {images.length > 0 && images.length < MIN_RECOMMENDED_IMAGES ? (
              <p className="text-xs text-muted-foreground">
                {t("stitching.tooFewImagesHint", { min: MIN_RECOMMENDED_IMAGES })}
              </p>
            ) : null}
          </div>

          <div className="space-y-1.5">
            <Label htmlFor="stitching-name">{t("stitching.nameLabel")}</Label>
            <Input
              id="stitching-name"
              value={taskName}
              onChange={(e) => setTaskName(e.target.value)}
              placeholder={t("stitching.namePlaceholder")}
              disabled={running}
            />
          </div>

          <label className="flex items-center gap-2 text-sm" htmlFor="stitching-fast-orthophoto">
            <input
              id="stitching-fast-orthophoto"
              type="checkbox"
              checked={fastOrthophoto}
              onChange={(e) => setFastOrthophoto(e.target.checked)}
              disabled={running}
              className="h-4 w-4 rounded border-input"
            />
            {t("stitching.fastOrthophoto")}
          </label>

          {progress ? (
            <p className="flex items-center gap-2 text-sm text-muted-foreground">
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
              {progressPct !== undefined
                ? t("stitching.progressPct", { pct: progressPct })
                : t("stitching.progressRunning")}
            </p>
          ) : null}

          {done ? (
            <p className="flex items-center gap-2 text-sm text-emerald-600">
              <CheckCircle2 className="h-3.5 w-3.5" />
              {t("stitching.done")}
            </p>
          ) : null}

          {error ? <p className="text-sm text-destructive">{error}</p> : null}
        </div>

        <div className="flex items-center justify-end gap-2">
          <Button variant="outline" onClick={() => handleOpenChange(false)} disabled={running}>
            {t("common.close")}
          </Button>
          <Button
            onClick={() => void handleRun()}
            disabled={running || images.length === 0 || status?.available === false}
          >
            {running ? (
              <Loader2 className="me-2 h-4 w-4 animate-spin" />
            ) : (
              <Play className="me-2 h-4 w-4" />
            )}
            {t("stitching.run")}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
