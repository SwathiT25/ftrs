import { useState, useEffect, useRef } from 'react';
import PlaneIcon from '../ui/PlaneIcon';

function easeInOutQuad(t) {
  return t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;
}

function shortestAngleDelta(from, to) {
  return ((to - from + 540) % 360) - 180;
}

/**
 * SVG-positioned flight icon — used for non-Leaflet rendering contexts.
 * Position is in percent (0–100) of the parent container.
 */
export default function FlightIcon({ flight, selected, onClick, onMouseEnter, onMouseLeave }) {
  const [targetPx, targetPy] = flight.position || [0, 0];
  const targetHdg = flight.heading ?? 0;

  const [rendPos, setRendPos] = useState([targetPx, targetPy]);
  const [rendHdg, setRendHdg] = useState(targetHdg);

  const prevPosRef = useRef([targetPx, targetPy]);
  const prevHdgRef = useRef(targetHdg);
  const animRef = useRef(null);

  useEffect(() => {
    const startPx = prevPosRef.current[0];
    const startPy = prevPosRef.current[1];
    const startHdg = prevHdgRef.current;

    const dPx = targetPx - startPx;
    const dPy = targetPy - startPy;
    const dHdg = shortestAngleDelta(startHdg, targetHdg);

    if (Math.abs(dPx) < 0.001 && Math.abs(dPy) < 0.001 && Math.abs(dHdg) < 0.1) {
      setRendPos([targetPx, targetPy]);
      setRendHdg(targetHdg);
      prevPosRef.current = [targetPx, targetPy];
      prevHdgRef.current = targetHdg;
      return;
    }

    const startTime = performance.now();
    const DURATION = 1200; // ~1.2s interpolation

    const animate = (now) => {
      const elapsed = now - startTime;
      const progress = Math.min(elapsed / DURATION, 1);
      const ease = easeInOutQuad(progress);

      const curPx = startPx + dPx * ease;
      const curPy = startPy + dPy * ease;
      const curHdg = (startHdg + dHdg * ease + 360) % 360;

      setRendPos([curPx, curPy]);
      setRendHdg(curHdg);

      if (progress < 1) {
        animRef.current = requestAnimationFrame(animate);
      } else {
        prevPosRef.current = [targetPx, targetPy];
        prevHdgRef.current = targetHdg;
      }
    };

    animRef.current = requestAnimationFrame(animate);

    return () => {
      if (animRef.current) cancelAnimationFrame(animRef.current);
    };
  }, [targetPx, targetPy, targetHdg]);

  const [px, py] = rendPos;

  return (
    <div
      className="absolute cursor-pointer"
      style={{
        transform: `translate(calc(${px}% - 50%), calc(${py}% - 50%))`,
        willChange: 'transform',
        zIndex: selected ? 20 : 10,
      }}
      onClick={() => onClick(flight.id)}
      onMouseEnter={onMouseEnter}
      onMouseLeave={onMouseLeave}
    >
      <PlaneIcon
        size={selected ? 14 : 10}
        color={flight.color}
        heading={rendHdg}
        className="hover:scale-125"
      />
    </div>
  );
}
