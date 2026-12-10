import { useEffect, useId, useMemo, useRef, useState } from 'react';
import FlightCard from './FlightCard';

const ESTIMATED_CARD_HEIGHT = 132;
const ESTIMATED_BORDER_CARD_HEIGHT = 164;
const COMPACT_ROW_HEIGHT = 38;
const ROW_GAP = 10;
const OVERSCAN = 5;

function itemKey(flight, index) {
  return String(flight?.id || flight?.hex || `flight-${index}`);
}

function estimateHeight(flight, density) {
  if (density === 'compact') return COMPACT_ROW_HEIGHT;
  return flight?.raw?.border_zone && flight.raw.border_zone !== 'NONE'
    ? ESTIMATED_BORDER_CARD_HEIGHT
    : ESTIMATED_CARD_HEIGHT;
}

export default function VirtualizedFlightList({
  items,
  selectedId,
  selectFlight,
  isWatchlisted,
  toggleWatchlist,
  label,
  density = 'cards',
  className = '',
}) {
  const listId = useId();
  const viewportRef = useRef(null);
  const observerRef = useRef(null);
  const nodesRef = useRef(new Map());
  const measuredHeightsRef = useRef(new Map());
  const densityRef = useRef(density);
  const [scrollTop, setScrollTop] = useState(0);
  const [viewportHeight, setViewportHeight] = useState(0);
  const [measureVersion, setMeasureVersion] = useState(0);
  const selectedIndex = items.findIndex(item => String(item?.id || item?.hex) === String(selectedId));
  const [activeIndex, setActiveIndex] = useState(selectedIndex);

  useEffect(() => {
    if (selectedIndex >= 0) setActiveIndex(selectedIndex);
  }, [selectedId, selectedIndex]);

  useEffect(() => {
    const viewport = viewportRef.current;
    if (!viewport) return undefined;
    const measureViewport = () => setViewportHeight(viewport.clientHeight);
    measureViewport();
    window.addEventListener('resize', measureViewport);
    const resizeObserver = typeof ResizeObserver === 'undefined'
      ? null
      : new ResizeObserver(measureViewport);
    resizeObserver?.observe(viewport);
    return () => {
      window.removeEventListener('resize', measureViewport);
      resizeObserver?.disconnect();
    };
  }, []);

  useEffect(() => {
    if (typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver(entries => {
      let changed = false;
      for (const entry of entries) {
        const key = entry.target.dataset.virtualKey;
        if (!key) continue;
        const height = entry.borderBoxSize?.[0]?.blockSize || entry.contentRect.height;
        if (height > 0 && Math.abs((measuredHeightsRef.current.get(key) || 0) - height) > 1) {
          measuredHeightsRef.current.set(key, height);
          changed = true;
        }
      }
      if (changed) setMeasureVersion(version => version + 1);
    });
    observerRef.current = observer;
    nodesRef.current.forEach(node => observer.observe(node));
    return () => {
      observer.disconnect();
      observerRef.current = null;
    };
  }, []);

  const offsets = useMemo(() => {
    // Heights measured under another density are stale; drop them so offsets restart from the estimate.
    if (densityRef.current !== density) {
      densityRef.current = density;
      measuredHeightsRef.current.clear();
    }
    const values = new Array(items.length + 1);
    values[0] = 0;
    items.forEach((item, index) => {
      const key = itemKey(item, index);
      const height = measuredHeightsRef.current.get(key) || estimateHeight(item, density);
      values[index + 1] = values[index] + height + ROW_GAP;
    });
    return values;
  }, [items, measureVersion, density]);

  const { firstVisible, endIndex } = useMemo(() => {
    const height = viewportHeight || 600;
    const top = Math.min(scrollTop, Math.max(0, offsets[items.length] - height));
    let low = 0;
    let high = items.length;
    while (low < high) {
      const middle = (low + high) >> 1;
      if (offsets[middle + 1] <= top) low = middle + 1;
      else high = middle;
    }
    const firstVisible = Math.max(0, low - OVERSCAN);
    high = items.length;
    while (low < high) {
      const middle = (low + high) >> 1;
      if (offsets[middle] < top + height) low = middle + 1;
      else high = middle;
    }
    return { firstVisible, endIndex: Math.min(items.length, low + OVERSCAN) };
  }, [items.length, offsets, scrollTop, viewportHeight]);
  const renderedIndices = useMemo(
    () => Array.from({ length: Math.max(0, endIndex - firstVisible) }, (_, offset) => firstVisible + offset),
    [firstVisible, endIndex],
  );

  const scrollToIndex = (index) => {
    const viewport = viewportRef.current;
    if (!viewport || index < 0 || index >= items.length) return;
    const top = offsets[index];
    const bottom = offsets[index + 1] - ROW_GAP;
    if (top < viewport.scrollTop) viewport.scrollTop = top;
    else if (bottom > viewport.scrollTop + viewport.clientHeight) viewport.scrollTop = bottom - viewport.clientHeight;
  };

  const handleKeyDown = event => {
    if (event.target !== event.currentTarget) return;
    const current = Math.min(activeIndex, items.length - 1);
    let next = current;
    if (event.key === 'ArrowDown') next = Math.min(items.length - 1, Math.max(0, current + 1));
    else if (event.key === 'ArrowUp') next = Math.max(0, current < 0 ? items.length - 1 : current - 1);
    else if (event.key === 'Home') next = 0;
    else if (event.key === 'End') next = items.length - 1;
    else if (event.key === 'Enter' || event.key === ' ') {
      next = current;
    } else return;
    event.preventDefault();
    if (next < 0 || next >= items.length) return;
    setActiveIndex(next);
    scrollToIndex(next);
    const flight = items[next];
    selectFlight(flight.id || flight.hex, flight);
    setScrollTop(viewportRef.current?.scrollTop || 0);
  };

  const activeDescendant = activeIndex >= firstVisible && activeIndex < endIndex
    ? `${listId}-option-${activeIndex}`
    : undefined;

  return (
    <div
      ref={viewportRef}
      className={className}
      role="listbox"
      aria-label={`${label} (${items.length})`}
      data-total-count={items.length}
      aria-activedescendant={activeDescendant}
      tabIndex={0}
      onKeyDown={handleKeyDown}
      onScroll={event => setScrollTop(event.currentTarget.scrollTop)}
      onClickCapture={event => {
        const row = event.target.closest('[data-virtual-index]');
        if (row) {
          setActiveIndex(Number(row.dataset.virtualIndex));
          if (!event.target.closest('button')) viewportRef.current?.focus({ preventScroll: true });
        }
      }}
    >
      <div style={{ height: offsets[items.length] || 0, position: 'relative' }}>
        {renderedIndices.map(index => {
          const flight = items[index];
          const key = itemKey(flight, index);
          return (
            <div
              key={key}
              data-virtual-index={index}
              data-virtual-key={key}
              ref={node => {
                if (node) {
                  nodesRef.current.set(key, node);
                  observerRef.current?.observe(node);
                } else {
                  const previous = nodesRef.current.get(key);
                  if (previous) observerRef.current?.unobserve(previous);
                  nodesRef.current.delete(key);
                }
              }}
              style={{ position: 'absolute', top: offsets[index], left: 0, right: 0 }}
            >
              <FlightCard
                id={`${listId}-option-${index}`}
                role="option"
                aria-selected={String(selectedId) === String(flight?.id || flight?.hex)}
                aria-posinset={index + 1}
                aria-setsize={items.length}
                flight={flight}
                selected={String(selectedId) === String(flight?.id || flight?.hex)}
                selectFlight={selectFlight}
                starred={isWatchlisted(flight?.hex, flight?.callsign)}
                toggleWatchlist={toggleWatchlist}
                index={index}
                density={density}
              />
            </div>
          );
        })}
      </div>
    </div>
  );
}
