export interface Subsection { id: string; num: string; title: string }

export type Block =
  | { t: "h2"; id: string; num: string; title: string }
  | { t: "h3"; text: string }
  | { t: "p"; text: string }
  | { t: "ul"; items: string[] }
  | { t: "ol"; items: string[] }
  | { t: "table"; headers: string[]; rows: string[][]; widths?: number[] }
  | { t: "callout"; title: string; lines: string[] }
  | { t: "fig"; n: number; file: string; caption: string; w: number; h: number };

export interface Section {
  id: string;            // "s2"
  num: string;           // "2"
  title: string;
  subsections: Subsection[];
  blocks: Block[];
}

export interface FigureInfo { n: number; file: string; caption: string; w: number; h: number }

export interface GuideMeta {
  title: string;
  subtitle?: string;
  version?: string;
  docxFile: string;
  docxSize?: string;
}

export interface GuideContent { meta: GuideMeta; sections: Section[]; figures: FigureInfo[] }
