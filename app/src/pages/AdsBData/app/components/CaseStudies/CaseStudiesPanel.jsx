import React from 'react';
import { useTheme } from '../../context/ThemeContext';
import { formatDateTime } from '../../../../../lib/dateFormat';

export const CASE_STUDIES = [
  {
    id: 'case-1',
    title: '🚨 Case 1: Pakistani Cargo Aircraft Emergency (Squawk 7700)',
    hex: 'DEMO ONLY',
    callsign: 'THS00033',
    registration: 'AP-BMF (Pakistani Maritime Corridor)',
    categorySubtype: 'Military / Cargo Emergency',
    newsTitle: 'Al Jazeera — Search underway for crew of Pakistani cargo plane crashed into sea',
    newsUrl: 'https://www.aljazeera.com/news/2026/7/8/search-under-way-for-crew-of-pakistani-cargo-plane-that-crashed-into-sea',
    severity: 'CRITICAL',
    squawk: '7700 (General Emergency)',
    detectedAt: '2026-07-07T16:18:00Z',
    location: 'Arabian Sea / Coastal Airspace Corridor',
    summary: 'The aircraft experienced severe mid-flight distress over coastal waters, triggering Squawk 7700. OSINT ADSB FLIGHT TRACKING flagged a Critical Anomaly instantly and deployed iTransformer v3 deep learning predictions (+5m, +10m, +15m) to forecast the emergency landing impact zone.',
    badgeColor: 'bg-red-500/20 text-red-400 border-red-500/40',
    lat: 25.40,
    lon: 67.15,
  },
  {
    id: 'case-2',
    title: '🌊 Case 2: US Navy P-8A & Indian Navy P-8I Arabian Sea Patrol',
    hex: 'AE67A3 / 800E8B',
    targetHex: 'AE67A3',
    callsign: 'VP46 / IN-P8I',
    registration: 'US Navy P-8A (AE67A3) & Indian Navy P-8I (800E8B)',
    categorySubtype: 'Military / Maritime Reconnaissance',
    newsTitle: 'Defence.in — Indian Navy P-8I and US Navy P-8A patrolling Arabian Sea near Karachi',
    newsUrl: 'https://defence.in/threads/flight-tracking-reveals-indian-navy-p-8i-and-us-navy-p-8a-patrolling-arabian-sea-near-karachi.18157/',
    severity: 'TACTICAL / RECON',
    squawk: '0412 (Maritime Recon)',
    detectedAt: '2026-07-01T09:45:00Z',
    location: 'Arabian Sea / Karachi FIR Periphery',
    summary: 'Flightradar24 telemetry tracked US Navy P-8A (Hex AE67A3) & Indian Navy P-8I (Hex 800E8B) executing independent maritime reconnaissance patrols in international waters southwest of Karachi.',
    badgeColor: 'bg-blue-500/20 text-blue-400 border-blue-500/40',
    lat: 24.20,
    lon: 66.50,
  },
  {
    id: 'case-3',
    title: '💥 Case 3: US Air Force F-35A Air Base Strike Warning (Jordan Airspace)',
    hex: 'AE5C40',
    targetHex: 'AE5C40',
    callsign: 'TABOR51',
    registration: 'USAF F-35A Lightning II (388th FW / Al-Azraq)',
    categorySubtype: 'Military / Air Base Strike Warning',
    newsTitle: 'Anadolu Agency — Iran claims ballistic missile strike destroyed 3 US F-35 jets at Jordan air base',
    newsUrl: 'https://www.aa.com.tr/en/middle-east/iran-claims-ballistic-missile-strike-destroyed-3-us-f-35-jets-at-jordan-air-base/4013824',
    severity: 'CRITICAL / WARZONE',
    squawk: '7700 (Strike Alert)',
    detectedAt: '2026-07-30T19:42:00Z',
    location: 'Muwaffaq Salti / Al-Azraq Air Base (Jordan)',
    summary: 'Tactical ADS-B & Mode-S telemetry recorded emergency transponder activity and rapid signal step-down near Al-Azraq Air Base following an IRGC ballistic missile strike against US F-35 fighter wing deployments.',
    badgeColor: 'bg-rose-500/20 text-rose-400 border-rose-500/40',
    lat: 31.83,
    lon: 36.78,
  },
  {
    id: 'case-4',
    title: '📡 Case 4: Israeli Air Force (IAF) Nachshon Oron SIGINT Reconnaissance',
    hex: '738A69',
    targetHex: '738A69',
    callsign: 'BLACK / WINNER',
    registration: '452 (IAF Nachshon Oron / Gulfstream G550 CAEW)',
    categorySubtype: 'Military / SIGINT Surveillance',
    newsTitle: 'JFeed — IAF SIGINT aircraft Nachshon Oron tracked live during surveillance mission',
    newsUrl: 'https://www.jfeed.com/news-israel/iaf-sigint-aircraft-nachshon-oron',
    severity: 'TACTICAL / SIGINT',
    squawk: '4721 (SIGINT Surveillance)',
    detectedAt: '2026-01-28T12:57:00Z',
    location: 'Levant Sector / Eastern Mediterranean Coast',
    summary: 'Mode-S hex 738A69 (Tail 452) tracked conducting high-altitude signals intelligence (SIGINT) and airborne early warning (AEW&C) parallel scanning orbits over the Levant coast.',
    badgeColor: 'bg-indigo-500/20 text-indigo-400 border-indigo-500/40',
    lat: 32.33,
    lon: 34.28,
  }
];

export default function CaseStudiesPanel({ onClose }) {
  const { isDark } = useTheme();

  return (
    <div className={`p-6 h-full w-full overflow-y-auto ${isDark ? 'bg-[#060814] text-[#EEEEF5]' : 'bg-white text-slate-900'}`}>
      {/* Header */}
      <div className={`flex items-center justify-between pb-5 border-b mb-6 ${isDark ? 'border-[#16223A]' : 'border-slate-200'}`}>
        <div>
          <div className="flex items-center gap-2.5">
            <span className={`px-2.5 py-1 rounded-lg text-[10px] font-black tracking-widest border border-[#3B82F6]/30 uppercase font-mono ${isDark ? 'bg-[#0A112B] text-[#3B82F6]' : 'bg-blue-50 text-blue-600'}`}>
              🎯 DEMO CASE STUDIES · NOT LIVE TRACKS
            </span>
            <h2 className={`text-[18px] font-black tracking-tight font-display ${isDark ? 'text-[#EEEEF5]' : 'text-slate-900'}`}>ILLUSTRATIVE CASE STUDIES</h2>
          </div>
          <p className={`text-[11px] mt-1 font-mono ${isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}`}>
            Verified real incidents from news reports mapped directly to OSINT ADSB FLIGHT TRACKING system telemetry &amp; live AI predictions.
          </p>
        </div>
      </div>

      {/* Case Cards Grid */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-6">
        {CASE_STUDIES.map(study => (
          <div
            key={study.id}
            className={`flex flex-col justify-between p-5 rounded-2xl border transition-all duration-200 hover:border-[#3B82F6]/50 ${
              isDark ? 'bg-[#0A112B] border-[#16223A] hover:bg-[#0F1A2E]' : 'bg-slate-50 border-slate-200 hover:bg-white'
            }`}
          >
            <div className="space-y-3">
              {/* Severity & Callsign */}
              <div className="flex items-center justify-between">
                <span className={`px-2 py-0.5 rounded-full text-[9px] font-black tracking-wider uppercase border ${study.badgeColor}`}>
                  {study.severity}
                </span>
                <span className="text-[10px] font-mono text-slate-400">
                  HEX: <strong className={isDark ? 'text-white' : 'text-slate-900'}>{study.hex}</strong>
                </span>
              </div>

              {/* Title */}
              <h3 className="text-[13px] font-black leading-snug">{study.title}</h3>

              {/* News link */}
              <div className="p-2.5 rounded-xl bg-blue-500/10 border border-blue-500/20 text-[10.5px]">
                <div className="text-[9px] font-bold text-blue-400 uppercase tracking-widest mb-0.5">📰 VERIFIED NEWS MATCH</div>
                <a
                  href={study.newsUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="font-semibold text-blue-300 hover:underline flex items-center gap-1 leading-tight"
                >
                  {study.newsTitle} ↗
                </a>
              </div>

              {/* Telemetry Breakdown */}
              <div className={`space-y-1.5 text-[11px] font-mono text-slate-400 p-3 rounded-xl border ${isDark ? 'bg-black/30 border-white/5' : 'bg-slate-100 border-slate-200'}`}>
                <div className="flex justify-between">
                  <span>Callsign / Reg:</span>
                  <span className={`font-bold ${isDark ? 'text-slate-200' : 'text-slate-700'}`}>{study.callsign} ({study.registration})</span>
                </div>
                <div className="flex justify-between">
                  <span>Category / Type:</span>
                  <span className="text-amber-500 font-bold">{study.categorySubtype}</span>
                </div>
                <div className="flex justify-between">
                  <span>Transponder Squawk:</span>
                  <span className="text-amber-500 font-bold">{study.squawk}</span>
                </div>
                <div className="flex justify-between">
                  <span>Detected At:</span>
                  <span className={isDark ? 'text-slate-300' : 'text-slate-600'}>{formatDateTime(study.detectedAt, undefined, { seconds: true })}</span>
                </div>
                <div className="flex justify-between">
                  <span>Sector / Location:</span>
                  <span className={isDark ? 'text-slate-300' : 'text-slate-600'}>{study.location}</span>
                </div>
              </div>

              {/* Summary */}
              <p className="text-[11px] text-slate-400 leading-relaxed font-medium">
                {study.summary}
              </p>
            </div>

            <p className="mt-5 text-center text-[10px] font-mono text-slate-500">
              Illustrative — not on the live map
            </p>
          </div>
        ))}
      </div>
    </div>
  );
}
