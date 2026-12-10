import { addRasterToMap } from "@geoint/plugins";
import { useAppStore } from "@geoint/core";
import {
  fetchQuickAddResultFile,
  inspectAutoQuickAdd,
  pollConversionJobUntilDone,
  runAutoQuickAdd,
  type AutoQuickAddInspection,
  type ImportedSublayer,
} from "@geoint/processing";
import { Button, Input } from "@geoint/ui";
import type { FeatureCollection } from "geojson";
import { FileUp, Loader2 } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { createAppAPI } from "../../../../hooks/usePlugins";
import {
  createBaseLayer,
  fileNameFromPath,
  layerNameFromPath,
} from "../helpers";
import { AddDataSourceForm, useAddDataSource } from "../shared";
import { classifyGeospatialFile } from "../../../../lib/geospatial-formats";

type ImportGroup = {
  id: string;
  files: File[];
  primary: File;
};

type ImportPlan = {
  group: ImportGroup;
  inspection: AutoQuickAddInspection;
  selected: number[];
};

type ImportTask = {
  plan: ImportPlan;
  layerIndex?: number;
};

type LoadedImport = {
  task: ImportTask;
  blob: Blob;
  isRaster: boolean;
  name: string;
  order: number;
};

// These are sidecars, not independent datasets. They remain beside the primary
// file in one upload so GDAL can use the same companion-file semantics as a
// desktop import dialog.
const COMPANION_SUFFIXES = [
  ".shx",
  ".dbf",
  ".prj",
  ".qpj",
  ".cpg",
  ".sbn",
  ".sbx",
  ".fbn",
  ".fbx",
  ".ain",
  ".aih",
  ".ixs",
  ".mxs",
  ".atx",
  ".tfw",
  ".tifw",
  ".tiffw",
  ".jgw",
  ".jp2w",
  ".pgw",
  ".wld",
  ".aux",
  ".ovr",
  ".hdr",
  ".bil",
  ".bip",
  ".bsq",
];

function stemKey(filename: string): string {
  const lower = filename.toLowerCase();
  if (lower.endsWith(".aux.xml")) return lower.slice(0, -8);
  const dot = lower.lastIndexOf(".");
  return dot > 0 ? lower.slice(0, dot) : lower;
}

function isCompanion(filename: string): boolean {
  const lower = filename.toLowerCase();
  return COMPANION_SUFFIXES.some((suffix) => lower.endsWith(suffix));
}

function groupSelectedFiles(files: File[]): ImportGroup[] {
  const groups: Array<{ key: string; files: File[] }> = [];
  for (const file of files) {
    const companion = isCompanion(file.name);
    const key = stemKey(file.name);
    const existing = companion
      ? groups.find((group) => group.key === key)
      : undefined;
    if (existing) {
      existing.files.push(file);
    } else {
      groups.push({ key, files: [file] });
    }
  }

  const priority = [
    ".shp",
    ".gpkg",
    ".geojson",
    ".json",
    ".parquet",
    ".fgb",
    ".nc",
    ".nc4",
    ".hdf",
    ".h5",
    ".grib",
    ".grb",
    ".tif",
    ".tiff",
    ".jp2",
    ".img",
    ".dat",
  ];
  return groups.map((group, index) => ({
    id: `${group.key}-${index}`,
    files: group.files,
    primary:
      [...group.files].sort((left, right) => {
        const leftIndex = priority.findIndex((suffix) =>
          left.name.toLowerCase().endsWith(suffix),
        );
        const rightIndex = priority.findIndex((suffix) =>
          right.name.toLowerCase().endsWith(suffix),
        );
        return (leftIndex < 0 ? priority.length : leftIndex) -
          (rightIndex < 0 ? priority.length : rightIndex);
      })[0],
  }));
}

function selectedLayerIndexes(plan: ImportPlan): number[] {
  if (plan.selected.length) return plan.selected;
  if (plan.inspection.sublayers.length) return [0];
  return [];
}

function layerDescription(layer: ImportedSublayer): string {
  const dimensions =
    layer.width && layer.height ? `${layer.width} × ${layer.height}` : "dimensions unavailable";
  const bands = layer.count ? `${layer.count} band${layer.count === 1 ? "" : "s"}` : "";
  const reference = layer.georeferenced ? layer.crs || "georeferenced" : "no geographic reference";
  const storage = [layer.dtype, layer.units].filter(Boolean).join(" ");
  return [dimensions, bands, storage, reference].filter(Boolean).join(" · ");
}

/**
 * Browser import with provider inspection, inner-layer selection, companion
 * grouping, and an isolated queue for independent files. A failure in one
 * selected file never prevents the remaining files from being attempted.
 */
interface QuickAddSourceProps {
  /** Files passed by DesktopShell after a container dataset was dropped. */
  initialFiles?: File[];
}

export function QuickAddSource({ initialFiles }: QuickAddSourceProps) {
  const { t } = useTranslation();
  const [defaultName] = useState(() => t("addData.quickAdd.defaultName"));
  const source = useAddDataSource(defaultName);
  const [selectedFiles, setSelectedFiles] = useState<File[]>([]);
  const [pendingPlans, setPendingPlans] = useState<ImportPlan[] | null>(null);
  const [isRunning, setIsRunning] = useState(false);
  const [progressMessage, setProgressMessage] = useState<string | null>(null);
  const [sublayerQuery, setSublayerQuery] = useState("");
  const [addToGroup, setAddToGroup] = useState(true);
  const runSeq = useRef(0);

  const inspectFiles = useCallback(
    async (files: File[]) => {
      if (!files.length) return;
      const requestId = ++runSeq.current;
      setIsRunning(true);
      setProgressMessage(
        "Inspecting " + files.length + " file" + (files.length === 1 ? "" : "s") + "…",
      );
      source.setError(null);
      try {
        const groups = groupSelectedFiles(files);
        const plans: ImportPlan[] = [];
        for (const group of groups) {
          const inspection = await inspectAutoQuickAdd(group.files, group.primary.name);
          if (requestId !== runSeq.current) return;
          plans.push({
            group,
            inspection,
            selected: inspection.sublayers.map((_, index) => index),
          });
        }
        if (requestId !== runSeq.current) return;
        setPendingPlans(
          plans.some((plan) => plan.inspection.sublayers.length > 0) ? plans : null,
        );
      } catch (error) {
        if (requestId === runSeq.current) {
          source.setError(error instanceof Error ? error.message : String(error));
        }
      } finally {
        if (requestId === runSeq.current) {
          setIsRunning(false);
          setProgressMessage(null);
        }
      }
    },
    [source.setError],
  );

  const initialFilesKey =
    initialFiles?.map((file) => file.name + ":" + file.size + ":" + file.lastModified).join("|") ?? "";

  useEffect(() => {
    if (!initialFiles?.length || !initialFilesKey) return;
    setSelectedFiles(initialFiles);
    setPendingPlans(null);
    source.setLayerName((current) =>
      current.trim() && current !== defaultName
        ? current
        : layerNameFromPath(initialFiles[0].name, defaultName),
    );
    void inspectFiles(initialFiles);
  }, [defaultName, initialFiles, initialFilesKey, inspectFiles, source.setLayerName]);

  const handleChooseFile = () => {
    // Cancel an inspection started for a previous picker/drop selection.
    runSeq.current += 1;
    source.setError(null);
    setPendingPlans(null);
    const input = document.createElement("input");
    input.type = "file";
    input.multiple = true;
    input.onchange = () => {
      const files = input.files ? Array.from(input.files) : [];
      if (!files.length) return;
      setSelectedFiles(files);
      source.setLayerName((current) =>
        current.trim() && current !== defaultName
          ? current
          : layerNameFromPath(files[0].name, defaultName),
      );
    };
    input.click();
  };

  const loadPlans = async (plans: ImportPlan[], requestId: number) => {
    const tasks: ImportTask[] = [];
    for (const plan of plans) {
      const indexes = selectedLayerIndexes(plan);
      // A provider that has no reported sublayers still gets one conversion.
      if (!plan.inspection.sublayers.length) {
        tasks.push({ plan });
      } else {
        for (const layerIndex of indexes) tasks.push({ plan, layerIndex });
      }
    }
    if (!tasks.length) throw new Error("Select at least one inner layer to load.");

    const loaded: LoadedImport[] = [];
    const loadedIdsByGroup = new Map<string, string[]>();
    const failures: string[] = [];
    let cursor = 0;
    let completed = 0;
    const worker = async () => {
      while (true) {
        const taskIndex = cursor++;
        if (taskIndex >= tasks.length) return;
        const task = tasks[taskIndex];
        const filename = task.plan.group.primary.name;
        try {
          setProgressMessage(
            `${t("addData.quickAdd.converting")} ${filename} (${taskIndex + 1}/${tasks.length})`,
          );
          const started = await runAutoQuickAdd(
            task.plan.group.files,
            filename,
            task.layerIndex,
          );
          if (requestId !== runSeq.current) return;
          const finished = await pollConversionJobUntilDone(started.id);
          if (finished.status !== "succeeded") {
            throw new Error(finished.error || t("addData.quickAdd.errorConvertFailed"));
          }
          const isRaster = Boolean(finished.outputs?.cog);
          if (
            isRaster &&
            finished.result &&
            typeof finished.result === "object" &&
            (finished.result as { georeferenced?: unknown }).georeferenced === false
          ) {
            await fetchQuickAddResultFile(finished.id);
            const selected = task.layerIndex === undefined
              ? ""
              : `, inner layer ${task.layerIndex + 1}`;
            throw new Error(
              `${filename}${selected} was read successfully but has no geographic reference. ` +
                "Provide its CRS or geolocation companion data before adding it to the map.",
            );
          }
          setProgressMessage(`${t("addData.quickAdd.fetchingResult")} ${filename}`);
          const blob = await fetchQuickAddResultFile(finished.id);
          const selected = task.plan.inspection.sublayers.find(
            (layer) => layer.index === task.layerIndex,
          );
          const sourceName = layerNameFromPath(filename, defaultName);
          const name =
            tasks.length === 1
              ? source.layerName.trim() || sourceName
              : `${sourceName}${selected ? ` — ${selected.name}` : ""}`;
          loaded.push({ task, blob, isRaster, name, order: taskIndex });
          completed += 1;
          setProgressMessage(`${t("addData.quickAdd.converting")} ${completed}/${tasks.length}`);
        } catch (error) {
          failures.push(
            `${filename}${task.layerIndex === undefined ? "" : ` [layer ${task.layerIndex + 1}]`}: ${
              error instanceof Error ? error.message : String(error)
            }`,
          );
        }
      }
    };

    // Conversion jobs are independent and bounded so a folder-sized selection
    // does not overload the browser or backend. Map insertion happens below in
    // a deterministic order after every successful result has been fetched.
    const workerCount = Math.min(3, tasks.length);
    await Promise.all(Array.from({ length: workerCount }, () => worker()));
    if (requestId !== runSeq.current) return;

    loaded.sort((left, right) => left.order - right.order);
    let didZoom = false;
    const mapApi = createAppAPI(source.shell.mapControllerRef);
    for (const result of loaded) {
      const selected = result.task.plan.inspection.sublayers.find(
        (layer) => layer.index === result.task.layerIndex,
      );
      if (result.isRaster) {
        const rasterFile = new File([result.blob], `${result.name}.tif`, {
          type: "image/tiff",
        });
        const layerId = await addRasterToMap(mapApi, rasterFile, {
          name: result.name,
          beforeId: source.beforeLayer || undefined,
          zoomTo: !didZoom,
        });
        if (addToGroup) {
          const ids = loadedIdsByGroup.get(result.task.plan.group.id) ?? [];
          ids.push(layerId);
          loadedIdsByGroup.set(result.task.plan.group.id, ids);
        }
        didZoom = true;
      } else {
        const geojson = JSON.parse(await result.blob.text()) as FeatureCollection;
        const layer = {
          ...createBaseLayer(
            result.name,
            "geojson",
            { type: "geojson" },
            {
              sourceKind: "quick-add",
              sourceFileName: result.task.plan.group.primary.name,
              featureCount: geojson.features.length,
              sublayerIndex: result.task.layerIndex ?? null,
              sublayerName: selected?.name ?? null,
            },
            { geojson },
          ),
          geojson,
          sourcePath: result.task.plan.group.primary.name,
        };
        source.shell.addLayer(layer, source.beforeLayer);
        if (addToGroup) {
          const ids = loadedIdsByGroup.get(result.task.plan.group.id) ?? [];
          ids.push(layer.id);
          loadedIdsByGroup.set(result.task.plan.group.id, ids);
        }
        if (!didZoom) {
          source.shell.mapControllerRef.current?.fitLayer(layer);
          didZoom = true;
        }
      }
    }

    if (addToGroup) {
      const addLayerGroup = useAppStore.getState().addLayerGroup;
      for (const plan of plans) {
        const ids = loadedIdsByGroup.get(plan.group.id);
        if (ids?.length) {
          addLayerGroup(layerNameFromPath(plan.group.primary.name, "Imported dataset"), ids);
        }
      }
    }

    if (!loaded.length) {
      throw new Error(failures.join("\n") || "No selected dataset could be loaded.");
    }
    if (failures.length) {
      throw new Error(
        `Loaded ${loaded.length} of ${tasks.length} item${tasks.length === 1 ? "" : "s"}.\n${failures.join("\n")}`,
      );
    }
    source.shell.closeDialog();
  };

  const handleSubmit = source.runSubmit(async () => {
    if (!selectedFiles.length) {
      throw new Error(t("addData.quickAdd.errorChooseFile"));
    }
    const requestId = ++runSeq.current;
    const special = selectedFiles.find((file) => {
      const kind = classifyGeospatialFile(file.name);
      return ["point-cloud", "mesh", "tile-container", "three-dimensional"].includes(kind);
    });
    if (special && !/\.mbtiles$/i.test(special.name)) {
      throw new Error(
        `${special.name} uses a dedicated native reader. Use its dedicated viewer instead of the file importer.`,
      );
    }

    setIsRunning(true);
    try {
      let plans = pendingPlans;
      if (!plans) {
        const groups = groupSelectedFiles(selectedFiles);
        setProgressMessage(`${t("addData.quickAdd.uploading")} (${groups.length} file${groups.length === 1 ? "" : "s"})`);
        plans = [];
        for (const group of groups) {
          const inspection = await inspectAutoQuickAdd(group.files, group.primary.name);
          plans.push({
            group,
            inspection,
            selected: inspection.sublayers.map((_, index) => index),
          });
        }
        if (plans.some((plan) => plan.inspection.sublayers.length > 1)) {
          setPendingPlans(plans);
          setProgressMessage(null);
          return;
        }
      }
      await loadPlans(plans, requestId);
      setPendingPlans(null);
    } finally {
      if (requestId === runSeq.current) {
        setIsRunning(false);
        setProgressMessage(null);
      }
    }
  });

  const toggleLayer = (planIndex: number, layerIndex: number) => {
    setPendingPlans((plans) =>
      plans?.map((plan, index) => {
        if (index !== planIndex) return plan;
        const selected = plan.selected.includes(layerIndex)
          ? plan.selected.filter((value) => value !== layerIndex)
          : [...plan.selected, layerIndex].sort((left, right) => left - right);
        return { ...plan, selected };
      }) ?? null,
    );
  };

  const selectAllLayers = (planIndex: number, select: boolean) => {
    setPendingPlans((plans) =>
      plans?.map((plan, index) =>
        index === planIndex
          ? {
              ...plan,
              selected: select
                ? plan.inspection.sublayers.map((_, layerIndex) => layerIndex)
                : [],
            }
          : plan,
      ) ?? null,
    );
  };

  const query = sublayerQuery.trim().toLocaleLowerCase();

  return (
    <AddDataSourceForm
      layerName={source.layerName}
      onLayerNameChange={source.setLayerName}
      beforeLayerId={source.beforeLayerId}
      onBeforeLayerIdChange={source.setBeforeLayerId}
      onSubmit={handleSubmit}
      error={source.error}
      submitDisabled={source.isSubmitting || isRunning || !selectedFiles.length}
    >
      <div className="space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          <Button
            type="button"
            variant="outline"
            onClick={handleChooseFile}
            disabled={isRunning || source.isSubmitting}
          >
            <FileUp className="me-2 h-3.5 w-3.5" />
            {t("addData.common.chooseFile")}
          </Button>
          <span className="min-w-0 truncate text-xs text-muted-foreground">
            {selectedFiles.length
              ? `${selectedFiles.length} file${selectedFiles.length === 1 ? "" : "s"} selected`
              : t("addData.common.noFileSelected")}
          </span>
        </div>

        {pendingPlans ? (
          <div className="space-y-3 rounded-md border border-border/70 p-3">
            <div className="space-y-2">
              <p className="text-sm font-medium">Select internal layers</p>
              <p className="text-xs text-muted-foreground">
                This dataset contains selectable variables or subdatasets. Choose the layers to
                add; each selected item becomes its own map layer, like QGIS.
              </p>
              <Input
                value={sublayerQuery}
                onChange={(event) => setSublayerQuery(event.target.value)}
                placeholder="Search internal layers…"
                aria-label="Search internal layers"
              />
              <label className="flex items-center gap-2 text-xs text-muted-foreground">
                <input
                  type="checkbox"
                  checked={addToGroup}
                  onChange={(event) => setAddToGroup(event.target.checked)}
                />
                Add selected layers to a group
              </label>
            </div>
            {pendingPlans.map((plan, planIndex) => (
              <div key={plan.group.id} className="space-y-2 rounded border border-border/60 p-2">
                <div className="flex items-center justify-between gap-2">
                  <span className="min-w-0 truncate text-xs font-medium">
                    {plan.group.primary.name}
                  </span>
                  <span className="flex shrink-0 gap-1">
                    <Button type="button" variant="ghost" onClick={() => selectAllLayers(planIndex, true)}>
                      All
                    </Button>
                    <Button type="button" variant="ghost" onClick={() => selectAllLayers(planIndex, false)}>
                      None
                    </Button>
                  </span>
                </div>
                {plan.inspection.sublayers
                  .filter((layer) => {
                    if (!query) return true;
                    return [layer.name, layer.description, layer.internal_path]
                      .filter(Boolean)
                      .some((value) => String(value).toLocaleLowerCase().includes(query));
                  })
                  .map((layer) => {
                  const checked = plan.selected.includes(layer.index);
                  const inputId = `quick-add-${planIndex}-${layer.index}`;
                  return (
                    <label key={layer.id} htmlFor={inputId} className="flex cursor-pointer items-start gap-2 text-xs">
                      <input
                        id={inputId}
                        type="checkbox"
                        checked={checked}
                        onChange={() => toggleLayer(planIndex, layer.index)}
                        className="mt-0.5"
                      />
                      <span className="min-w-0">
                        <span className="block font-medium">{layer.name}</span>
                        <span className="block text-muted-foreground">{layerDescription(layer)}</span>
                        {layer.internal_path && layer.internal_path !== layer.name ? (
                          <span className="block truncate text-[10px] text-muted-foreground/80" title={layer.internal_path}>
                            {layer.internal_path}
                          </span>
                        ) : null}
                        {layer.nodata !== undefined && layer.nodata !== null ? (
                          <span className="block text-[10px] text-muted-foreground">
                            NoData: {String(layer.nodata)}
                            {layer.scale !== undefined && layer.scale !== null
                              ? ` · scale ${layer.scale}`
                              : ""}
                            {layer.offset !== undefined && layer.offset !== null
                              ? ` · offset ${layer.offset}`
                              : ""}
                          </span>
                        ) : null}
                        {layer.error ? <span className="block text-destructive">{layer.error}</span> : null}
                      </span>
                    </label>
                  );
                  })}
                {query &&
                !plan.inspection.sublayers.some((layer) =>
                  [layer.name, layer.description, layer.internal_path]
                    .filter(Boolean)
                    .some((value) => String(value).toLocaleLowerCase().includes(query)),
                ) ? (
                  <p className="text-xs text-muted-foreground">No matching internal layers.</p>
                ) : null}
              </div>
            ))}
          </div>
        ) : null}

        {progressMessage ? (
          <p className="flex items-center gap-2 text-xs text-muted-foreground">
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
            {progressMessage}
          </p>
        ) : null}

        <p className="text-xs text-muted-foreground">{t("addData.quickAdd.help")}</p>
      </div>
    </AddDataSourceForm>
  );
}
