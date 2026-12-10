import { Input, Label, Select } from "@geoint/ui";
import { DateInput } from "../../../DateInput";
import { useEffect, useMemo, useState } from "react";
import { buildXyzLayer } from "../apply-service";
import { createXyzTileUrlTemplate } from "../../../../lib/xyz-url";
import {
  IMAGERY_SOURCE_CATALOG,
  resolveImagerySourceUrl,
  type ImagerySourceDefinition,
} from "../../../../lib/imagery-sources";
import { AddDataSourceForm, useAddDataSource } from "../shared";

const DEFAULT_SOURCE = IMAGERY_SOURCE_CATALOG[0];

function numberInRange(value: string, fallback: number, min: number, max: number): number {
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return fallback;
  return Math.min(max, Math.max(min, Math.round(parsed)));
}

/** Provider-aware imagery picker backed by the extensible imagery-sources registry. */
export function ImagerySourcesSource() {
  const source = useAddDataSource(DEFAULT_SOURCE.label);
  const [sourceId, setSourceId] = useState(DEFAULT_SOURCE.id);
  const definition = useMemo<ImagerySourceDefinition>(
    () => IMAGERY_SOURCE_CATALOG.find((candidate) => candidate.id === sourceId) ?? DEFAULT_SOURCE,
    [sourceId],
  );
  const [token, setToken] = useState("");
  const [date, setDate] = useState(definition.defaultDate ?? "");
  const [urlTemplate, setUrlTemplate] = useState(definition.urlTemplate);
  const [tileSize, setTileSize] = useState(String(definition.tileSize));
  const [minZoom, setMinZoom] = useState(String(definition.minZoom));
  const [maxZoom, setMaxZoom] = useState(String(definition.maxZoom));

  useEffect(() => {
    setToken("");
    setDate(definition.defaultDate ?? "");
    setUrlTemplate(definition.urlTemplate);
    setTileSize(String(definition.tileSize));
    setMinZoom(String(definition.minZoom));
    setMaxZoom(String(definition.maxZoom));
    source.setLayerName(definition.label);
  }, [definition, source.setLayerName]);

  const handleSubmit = source.runSubmit(() => {
    if (definition.requiresToken && !token.trim()) {
      throw new Error(`${definition.tokenLabel ?? "Provider token"} is required.`);
    }
    const resolvedUrl = resolveImagerySourceUrl(definition, { token, date });
    const editedUrl = urlTemplate.trim() === definition.urlTemplate ? resolvedUrl : urlTemplate.trim();
    const tileUrl = createXyzTileUrlTemplate(editedUrl);
    const min = numberInRange(minZoom, definition.minZoom, 0, 24);
    const max = numberInRange(maxZoom, definition.maxZoom, min, 24);
    const size = numberInRange(tileSize, definition.tileSize, 1, 4096);
    source.addAndClose(
      buildXyzLayer({
        name: source.layerName.trim() || definition.label,
        tileUrl,
        tileSize: String(size),
        shortUrl: false,
        minZoom: min,
        maxZoom: max,
        imagerySource: {
          id: definition.id,
          label: definition.label,
          attribution: definition.attribution,
          urlTemplate: editedUrl,
        },
      }),
    );
  });

  return (
    <AddDataSourceForm
      layerName={source.layerName}
      onLayerNameChange={source.setLayerName}
      beforeLayerId={source.beforeLayerId}
      onBeforeLayerIdChange={source.setBeforeLayerId}
      onSubmit={handleSubmit}
      error={source.error}
      submitDisabled={source.isSubmitting}
    >
      <div className="space-y-3">
        <div className="space-y-1.5">
          <Label htmlFor="imagery-source-provider">Imagery source</Label>
          <Select
            id="imagery-source-provider"
            value={sourceId}
            onChange={(event) => setSourceId(event.target.value)}
          >
            {IMAGERY_SOURCE_CATALOG.map((candidate) => (
              <option key={candidate.id} value={candidate.id}>
                {candidate.label}
              </option>
            ))}
          </Select>
          <p className="text-xs text-muted-foreground">{definition.description}</p>
        </div>

        {definition.requiresToken ? (
          <div className="space-y-1.5">
            <Label htmlFor="imagery-source-token">{definition.tokenLabel ?? "API token"}</Label>
            <Input
              id="imagery-source-token"
              type="password"
              autoComplete="off"
              placeholder={definition.tokenPlaceholder}
              value={token}
              onChange={(event) => setToken(event.target.value)}
            />
            <p className="text-xs text-amber-700 dark:text-amber-300">
              The provider token is placed in the tile URL and saved with this project. Use a
              restricted, browser-safe key.
            </p>
          </div>
        ) : null}

        {definition.defaultDate ? (
          <div className="space-y-1.5">
            <Label htmlFor="imagery-source-date">{definition.dateLabel ?? "Date"}</Label>
            <DateInput id="imagery-source-date" value={date} onChange={setDate} />
          </div>
        ) : null}

        <div className="grid gap-3 sm:grid-cols-[minmax(0,1fr)_7rem]">
          <div className="space-y-1.5">
            <Label htmlFor="imagery-source-url">Tile URL template</Label>
            <Input
              id="imagery-source-url"
              value={urlTemplate}
              onChange={(event) => setUrlTemplate(event.target.value)}
            />
            <p className="text-xs text-muted-foreground">
              Keep <code>{"{z}"}</code>, <code>{"{x}"}</code>, and <code>{"{y}"}</code> in the
              template. You can override a provider URL without changing the registry.
            </p>
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="imagery-source-tile-size">Tile size</Label>
            <Input
              id="imagery-source-tile-size"
              type="number"
              min="1"
              max="4096"
              value={tileSize}
              onChange={(event) => setTileSize(event.target.value)}
            />
          </div>
        </div>

        <div className="grid gap-3 sm:grid-cols-2">
          <div className="space-y-1.5">
            <Label htmlFor="imagery-source-min-zoom">Minimum zoom</Label>
            <Input
              id="imagery-source-min-zoom"
              type="number"
              min="0"
              max="24"
              value={minZoom}
              onChange={(event) => setMinZoom(event.target.value)}
            />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="imagery-source-max-zoom">Maximum zoom</Label>
            <Input
              id="imagery-source-max-zoom"
              type="number"
              min="0"
              max="24"
              value={maxZoom}
              onChange={(event) => setMaxZoom(event.target.value)}
            />
          </div>
        </div>

        <p className="break-words text-xs text-muted-foreground">
          Attribution: {definition.attribution.replace(/<[^>]+>/g, "")}
        </p>
      </div>
    </AddDataSourceForm>
  );
}
