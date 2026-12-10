import { useEffect, useState } from 'react';
import { getAircraftPhoto, isSafePhoto } from '../lib/aircraftPhoto';
import { symbolClassOf, symbolSvg, SYMBOL_LABELS } from '../lib/aircraftSymbols';

/** Photo block for the detail panel: exact aircraft, else its type, else the symbol illustration. Credit + link as the
 *  photo sources require. */
export default function AircraftPhoto({ flight }) {
  const [res, setRes] = useState(null);
  const hex = flight?.hex || flight?.raw?.hex;
  useEffect(() => {
    let alive = true;
    setRes(null);
    getAircraftPhoto(flight).then((r) => { if (alive) setRes(r); });
    return () => { alive = false; };
  }, [hex]);
  const cls = symbolClassOf(flight);
  const found = isSafePhoto(res);
  return (
    <div className="mb-3 rounded-lg overflow-hidden border border-slate-700/50 bg-[#101426] relative" style={{ height: 150 }}>
      {found ? (
        <>
          <a href={res.link || undefined} target="_blank" rel="noopener noreferrer" title="Open the photo page">
            <img src={res.thumb_url} alt="" referrerPolicy="no-referrer" className="w-full h-full object-cover"
                 onError={(e) => { e.currentTarget.style.display = 'none'; }} />
          </a>
          <div className="absolute inset-x-0 bottom-0 px-2 pt-4 pb-1 text-[10px] text-slate-100"
               style={{ background: 'linear-gradient(transparent, rgba(0,0,0,0.78))' }}>
            {res.level === 'type' ? 'Type photo' : 'Aircraft photo'} · © {res.credit} ·{' '}
            {res.source === 'planespotters' ? 'Planespotters.net' : (res.license || 'Wikimedia Commons')}
          </div>
        </>
      ) : (
        <div className="w-full h-full flex flex-col items-center justify-center text-slate-400 text-[10px] gap-1">
          <span style={{ opacity: 0.5 }} dangerouslySetInnerHTML={{ __html: symbolSvg(cls, '#94a3b8', 64) }} />
          <span>{SYMBOL_LABELS[cls]}{res ? ' · no photo available' : ' · loading photo…'}</span>
        </div>
      )}
    </div>
  );
}
