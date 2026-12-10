/** The night-light workspace's shared state (module level, so every panel and the map layers follow the same night): the list of nights, the chosen night and play. */
import { useSyncExternalStore } from "react";
import { fetchDates, type NightDay } from "./api";
import { defaultDate, fromHash, stepDate } from "./logic";

export type SatelliteChoice = "" | "noaa20" | "noaa21";
export interface NightState {
  days: NightDay[];
  date: string;
  satellite: SatelliteChoice;
  passFolder: string;
  lowMax: number;
  avgMax: number;
  minRad: number;
  maxRad: number;
  gamma: number;
  pctStretch: boolean;
  medianFilter: boolean;
  minNeighbors: number;
  cloudMask: boolean;
  moonFilter: boolean;
  szaFilter: boolean;
  vzaFilter: boolean;
  loadingLayer: string;
  loading: boolean;
  error: string;
  playing: boolean;
}

const INITIAL_STATE: NightState = {
  days: [],
  date: "",
  satellite: "",
  passFolder: "",
  lowMax: 5,
  avgMax: 30,
  minRad: 2.0,
  maxRad: 100.0,
  gamma: 1.0,
  pctStretch: false,
  medianFilter: false,
  minNeighbors: 1,
  cloudMask: false,
  moonFilter: false,
  szaFilter: false,
  vzaFilter: false,
  loadingLayer: "",
  loading: false,
  error: "",
  playing: false,
};

let state: NightState = { ...INITIAL_STATE };
const listeners = new Set<() => void>();
let timer = 0;

function set(patch: Partial<NightState>): void {
  state = { ...state, ...patch };
  for (const l of listeners) l();
}

export const getNightState = (): NightState => state;
const subscribe = (l: () => void): (() => void) => { listeners.add(l); return () => listeners.delete(l); };
export const useNightState = (): NightState => useSyncExternalStore(subscribe, getNightState, getNightState);
export const subscribeNight = subscribe;

export function setNightDate(date: string): void {
  if (date !== state.date || state.passFolder) set({ date, passFolder: "" });
}

export function setSatellite(satellite: SatelliteChoice): void {
  if (satellite !== state.satellite || state.passFolder) set({ satellite, passFolder: "" });
}

export function setPassFolder(passFolder: string): void {
  if (passFolder !== state.passFolder) set({ passFolder });
}

export function setThresholds(lowMax: number, avgMax: number): void {
  const lo = Math.max(0.1, Number(lowMax) || 5);
  const hi = Math.max(lo + 0.5, Number(avgMax) || 30);
  if (lo !== state.lowMax || hi !== state.avgMax) set({ lowMax: lo, avgMax: hi });
}

export function setDisplayRange(minRad: number, maxRad: number): void {
  const lo = Math.max(0.1, Math.min(50, Number(minRad) || 2.0));
  const hi = Math.max(lo + 1, Math.min(1000, Number(maxRad) || 100.0));
  if (lo !== state.minRad || hi !== state.maxRad) set({ minRad: lo, maxRad: hi });
}

export function setGamma(gamma: number): void {
  const g = Math.max(0.3, Math.min(3.5, Number(gamma) || 1.0));
  if (g !== state.gamma) set({ gamma: g });
}

export function setPctStretch(pctStretch: boolean): void {
  if (pctStretch !== state.pctStretch) set({ pctStretch });
}

export function setLoadingLayer(loadingLayer: string): void {
  if (loadingLayer !== state.loadingLayer) set({ loadingLayer });
}

export function setMedianFilter(medianFilter: boolean): void {
  if (medianFilter !== state.medianFilter) set({ medianFilter });
}

export function setMinNeighbors(minNeighbors: number): void {
  const v = Math.max(1, Math.min(7, Math.round(Number(minNeighbors) || 1)));
  if (v !== state.minNeighbors) set({ minNeighbors: v });
}

export function setCloudMask(cloudMask: boolean): void {
  if (cloudMask !== state.cloudMask) set({ cloudMask });
}

export function setMoonFilter(moonFilter: boolean): void {
  if (moonFilter !== state.moonFilter) set({ moonFilter });
}

export function setSzaFilter(szaFilter: boolean): void {
  if (szaFilter !== state.szaFilter) set({ szaFilter });
}

export function setVzaFilter(vzaFilter: boolean): void {
  if (vzaFilter !== state.vzaFilter) set({ vzaFilter });
}

export function resetDisplayControls(): void {
  set({
    minRad: 2.0,
    maxRad: 100.0,
    gamma: 1.0,
    pctStretch: false,
    medianFilter: false,
    cloudMask: false,
    moonFilter: false,
    szaFilter: false,
    vzaFilter: false,
  });
}

export function stepNight(step: 1 | -1, onlyAccepted = false): void {
  setNightDate(stepDate(state.days, state.date, step, onlyAccepted));
}

export function setPlaying(on: boolean): void {
  window.clearInterval(timer);
  if (on && state.days.length > 1) {
    timer = window.setInterval(() => {
      const next = stepDate(state.days, state.date, 1, true);
      if (next === state.date) { stopPlaying(); return; }
      setNightDate(next);
    }, 1400);
  }
  set({ playing: on && state.days.length > 1 });
}
function stopPlaying(): void { window.clearInterval(timer); set({ playing: false }); }

/** Load (or reload) the list of nights; the first load picks the night an alert link asks for, else the newest night that has light. */
export async function loadNights(): Promise<void> {
  set({ loading: true, error: "" });
  try {
    const days = await fetchDates();
    const wanted = fromHash(window.location.hash).date;
    set({ days, loading: false, date: state.date && days.some((d) => d.date === state.date) ? state.date : defaultDate(days, wanted) });
  } catch (e) {
    set({ loading: false, error: e instanceof Error ? e.message : "The nights could not be loaded." });
  }
}

export function resetNights(): void {
  window.clearInterval(timer);
  state = { ...INITIAL_STATE };
  for (const l of listeners) l();
}
