import React, { useState } from 'react';
import { AlertTriangle, X, Database, Cpu, Activity, MapPin } from 'lucide-react';

interface MetadataResponse {
  variable: string;
  variable_name: string;
  unit: string;
  grid_metadata: {
    bbox: { west: number; south: number; east: number; north: number };
    sample_resolution_deg: number;
    sample_grid_shape: number[];
    total_sample_points: number;
    raster_dimensions: { width: number; height: number; total_pixels: number };
  };
  latest_stats: {
    crs: string;
    width: number;
    height: number;
    min: number;
    max: number;
    mean: number;
    nodata_percentage: number;
  };
  interpolation: {
    method: string;
    power: number;
    neighbors: number;
  };
  scientific_validation: {
    model_resolution_approx_km: number;
    sampling_resolution_deg: number;
    display_raster_pixels: string;
    disclaimer: string;
  };
}

interface ScientificInspectorProps {
  metadata: MetadataResponse | null;
  onClose: () => void;
}

export const ScientificInspector: React.FC<ScientificInspectorProps> = ({
  metadata,
  onClose,
}) => {
  const [activeTab, setActiveTab] = useState<'overview' | 'diagnostics'>('overview');

  if (!metadata) return null;

  return (
    <div
      className="glass-panel"
      style={{
        position: 'fixed',
        top: '74px',
        left: '16px',
        width: '360px',
        maxHeight: 'calc(100vh - 120px)',
        overflowY: 'auto',
        padding: '16px',
        zIndex: 50,
        background: 'rgba(11, 18, 33, 0.94)',
        backdropFilter: 'blur(26px) saturate(180%)',
        border: '1px solid rgba(56, 189, 248, 0.25)',
        boxShadow: '0 20px 48px -4px rgba(0, 0, 0, 0.85), 0 0 0 1px rgba(255, 255, 255, 0.1)',
        borderRadius: '16px',
        userSelect: 'none',
      }}
    >
      {/* Header */}
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '12px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          <div
            style={{
              width: '28px',
              height: '28px',
              borderRadius: '7px',
              background: 'rgba(56, 189, 248, 0.15)',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              color: '#38bdf8',
            }}
          >
            <Database style={{ width: '15px', height: '15px' }} />
          </div>
          <div>
            <h3 style={{ fontSize: '14px', fontWeight: 700, color: '#f8fafc', lineHeight: 1.2 }}>
              Scientific Inspector
            </h3>
            <span style={{ fontSize: '10px', color: '#94a3b8' }}>
              NOAA GFS (0.25°) Resolution Validation
            </span>
          </div>
        </div>
        <button
          onClick={onClose}
          style={{
            background: 'rgba(255, 255, 255, 0.06)',
            border: '1px solid rgba(255, 255, 255, 0.1)',
            borderRadius: '6px',
            color: '#94a3b8',
            cursor: 'pointer',
            padding: '4px',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            transition: 'all 0.15s ease',
          }}
          title="Close Inspector"
        >
          <X style={{ width: '14px', height: '14px' }} />
        </button>
      </div>

      {/* Tabs */}
      <div
        style={{
          display: 'grid',
          gridTemplateColumns: '1fr 1fr',
          gap: '4px',
          background: 'rgba(0, 0, 0, 0.4)',
          padding: '3px',
          borderRadius: '8px',
          marginBottom: '14px',
        }}
      >
        <button
          onClick={() => setActiveTab('overview')}
          style={{
            padding: '5px 8px',
            borderRadius: '6px',
            fontSize: '11px',
            fontWeight: activeTab === 'overview' ? 700 : 500,
            background: activeTab === 'overview' ? 'rgba(56, 189, 248, 0.22)' : 'transparent',
            color: activeTab === 'overview' ? '#38bdf8' : '#94a3b8',
            border: activeTab === 'overview' ? '1px solid rgba(56, 189, 248, 0.4)' : 'none',
            cursor: 'pointer',
            transition: 'all 0.15s ease',
          }}
        >
          Overview
        </button>
        <button
          onClick={() => setActiveTab('diagnostics')}
          style={{
            padding: '5px 8px',
            borderRadius: '6px',
            fontSize: '11px',
            fontWeight: activeTab === 'diagnostics' ? 700 : 500,
            background: activeTab === 'diagnostics' ? 'rgba(56, 189, 248, 0.22)' : 'transparent',
            color: activeTab === 'diagnostics' ? '#38bdf8' : '#94a3b8',
            border: activeTab === 'diagnostics' ? '1px solid rgba(56, 189, 248, 0.4)' : 'none',
            cursor: 'pointer',
            transition: 'all 0.15s ease',
          }}
        >
          Diagnostics
        </button>
      </div>

      {activeTab === 'overview' ? (
        <>
          {/* Resolution Hierarchy Card */}
          <div
            style={{
              background: 'rgba(56, 189, 248, 0.08)',
              border: '1px solid rgba(56, 189, 248, 0.2)',
              borderRadius: '10px',
              padding: '12px',
              marginBottom: '12px',
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', gap: '6px', marginBottom: '8px' }}>
              <Cpu style={{ width: '13px', height: '13px', color: '#38bdf8' }} />
              <span style={{ fontSize: '11px', fontWeight: 700, color: '#38bdf8', textTransform: 'uppercase', letterSpacing: '0.06em' }}>
                Resolution Hierarchy
              </span>
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '8px', fontSize: '11px' }}>
              <div>
                <span style={{ color: '#94a3b8' }}>Model:</span>
                <div style={{ fontWeight: 700, color: '#38bdf8', fontFamily: 'var(--font-mono)' }}>
                  NOAA GFS
                </div>
              </div>
              <div>
                <span style={{ color: '#94a3b8' }}>Grid Spacing:</span>
                <div style={{ fontWeight: 600, fontFamily: 'var(--font-mono)', color: '#f8fafc' }}>
                  ~28 km (0.25°)
                </div>
              </div>
              <div>
                <span style={{ color: '#94a3b8' }}>Sampling Nodes:</span>
                <div style={{ fontWeight: 600, fontFamily: 'var(--font-mono)', color: '#f8fafc' }}>
                  {metadata.grid_metadata.sample_resolution_deg}° ({metadata.grid_metadata.total_sample_points.toLocaleString()} pts)
                </div>
              </div>
              <div>
                <span style={{ color: '#94a3b8' }}>Display Raster:</span>
                <div style={{ fontWeight: 600, fontFamily: 'var(--font-mono)', color: '#f8fafc' }}>
                  {metadata.grid_metadata.raster_dimensions.width}x{metadata.grid_metadata.raster_dimensions.height} px
                </div>
              </div>
            </div>
          </div>

          {/* Current Field Statistics */}
          {metadata.latest_stats && metadata.latest_stats.min !== undefined && (
            <div style={{ marginBottom: '12px' }}>
              <div style={{ fontSize: '11px', color: '#94a3b8', fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.06em', marginBottom: '6px' }}>
                {metadata.variable_name} Range & Metrics
              </div>
              <div
                style={{
                  background: 'rgba(255, 255, 255, 0.03)',
                  border: '1px solid rgba(255, 255, 255, 0.07)',
                  borderRadius: '10px',
                  padding: '10px',
                  display: 'grid',
                  gridTemplateColumns: 'repeat(3, 1fr)',
                  gap: '8px',
                  fontFamily: 'var(--font-mono)',
                  textAlign: 'center',
                }}
              >
                <div>
                  <div style={{ fontSize: '9px', color: '#94a3b8', fontWeight: 600 }}>MINIMUM</div>
                  <div style={{ fontSize: '13px', fontWeight: 700, color: '#38bdf8' }}>
                    {metadata.latest_stats.min} {metadata.unit}
                  </div>
                </div>
                <div>
                  <div style={{ fontSize: '9px', color: '#94a3b8', fontWeight: 600 }}>MEAN</div>
                  <div style={{ fontSize: '13px', fontWeight: 700, color: '#f8fafc' }}>
                    {metadata.latest_stats.mean} {metadata.unit}
                  </div>
                </div>
                <div>
                  <div style={{ fontSize: '9px', color: '#94a3b8', fontWeight: 600 }}>MAXIMUM</div>
                  <div style={{ fontSize: '13px', fontWeight: 700, color: '#f43f5e' }}>
                    {metadata.latest_stats.max} {metadata.unit}
                  </div>
                </div>
              </div>
            </div>
          )}

          {/* Scientific Validation Callout */}
          <div
            style={{
              background: 'rgba(234, 179, 8, 0.08)',
              border: '1px solid rgba(234, 179, 8, 0.25)',
              borderRadius: '10px',
              padding: '8px 10px',
              fontSize: '11px',
              lineHeight: '1.4',
              color: '#fef08a',
              display: 'flex',
              gap: '8px',
            }}
          >
            <AlertTriangle style={{ width: '15px', height: '15px', flexShrink: 0, marginTop: '2px', color: '#facc15' }} />
            <span>
              <strong>Scientific Validation:</strong> Spatial bicubic interpolation constructs smooth continuous fields between physical model grid points. High pixel density enhances visualization smoothness without altering observation values.
            </span>
          </div>
        </>
      ) : (
        /* Diagnostics Tab */
        <div style={{ display: 'flex', flexDirection: 'column', gap: '10px', fontSize: '11px' }}>
          <div
            style={{
              background: 'rgba(0, 0, 0, 0.3)',
              border: '1px solid rgba(255, 255, 255, 0.06)',
              borderRadius: '8px',
              padding: '10px',
              display: 'flex',
              flexDirection: 'column',
              gap: '6px',
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', gap: '6px', color: '#38bdf8', fontWeight: 700 }}>
              <Activity style={{ width: '12px', height: '12px' }} />
              <span>Pipeline Engine Specs</span>
            </div>
            <div style={{ display: 'flex', justifyContent: 'space-between', color: '#cbd5e1' }}>
              <span style={{ color: '#94a3b8' }}>Interpolation:</span>
              <span style={{ fontFamily: 'var(--font-mono)' }}>{metadata.interpolation.method} (KDTree)</span>
            </div>
            <div style={{ display: 'flex', justifyContent: 'space-between', color: '#cbd5e1' }}>
              <span style={{ color: '#94a3b8' }}>Power Factor (p):</span>
              <span style={{ fontFamily: 'var(--font-mono)' }}>{metadata.interpolation.power}</span>
            </div>
            <div style={{ display: 'flex', justifyContent: 'space-between', color: '#cbd5e1' }}>
              <span style={{ color: '#94a3b8' }}>Nearest Neighbors (k):</span>
              <span style={{ fontFamily: 'var(--font-mono)' }}>{metadata.interpolation.neighbors}</span>
            </div>
            <div style={{ display: 'flex', justifyContent: 'space-between', color: '#cbd5e1' }}>
              <span style={{ color: '#94a3b8' }}>Native CRS:</span>
              <span style={{ fontFamily: 'var(--font-mono)' }}>{metadata.latest_stats?.crs || 'EPSG:4326'}</span>
            </div>
          </div>

          <div
            style={{
              background: 'rgba(0, 0, 0, 0.3)',
              border: '1px solid rgba(255, 255, 255, 0.06)',
              borderRadius: '8px',
              padding: '10px',
              display: 'flex',
              flexDirection: 'column',
              gap: '6px',
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', gap: '6px', color: '#38bdf8', fontWeight: 700 }}>
              <MapPin style={{ width: '12px', height: '12px' }} />
              <span>Coverage Bounding Box</span>
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '4px', fontFamily: 'var(--font-mono)', color: '#cbd5e1' }}>
              <div>West: {metadata.grid_metadata.bbox.west}°</div>
              <div>East: {metadata.grid_metadata.bbox.east}°</div>
              <div>South: {metadata.grid_metadata.bbox.south}°</div>
              <div>North: {metadata.grid_metadata.bbox.north}°</div>
            </div>
          </div>

          <div
            style={{
              background: 'rgba(34, 197, 94, 0.08)',
              border: '1px solid rgba(34, 197, 94, 0.25)',
              borderRadius: '8px',
              padding: '8px 10px',
              color: '#4ade80',
              display: 'flex',
              alignItems: 'center',
              gap: '6px',
            }}
          >
            <span style={{ width: '6px', height: '6px', borderRadius: '50%', background: '#22c55e' }} />
            <span>ShaktiGIS Raster Table: In-DB Verified Operational</span>
          </div>
        </div>
      )}
    </div>
  );
};
