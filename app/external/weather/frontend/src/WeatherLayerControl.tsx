import React, { useState } from 'react';
import {
  Thermometer,
  Droplets,
  CloudRain,
  Wind,
  Cloud,
  Snowflake,
  Eye,
  EyeOff,
  Layers,
  Map as MapIcon,
  Satellite,
  ChevronLeft,
  ChevronRight,
  Sliders,
  RotateCcw
} from 'lucide-react';
import { BasemapStyle } from './weatherLayer';

export interface WeatherVariableMeta {
  id: string;
  name: string;
  unit: string;
  min: number;
  max: number;
}

interface WeatherLayerControlProps {
  variables?: WeatherVariableMeta[];
  activeVariable: string;
  isLayerVisible: boolean;
  opacity: number;
  basemapStyle: BasemapStyle;
  isLegendVisible?: boolean;
  onSelectVariable: (id: string) => void;
  onToggleVisibility: () => void;
  onOpacityChange: (val: number) => void;
  onBasemapChange: (style: BasemapStyle) => void;
  onToggleLegend?: () => void;
  onResetOpacity?: () => void;
}

const LAYER_ITEMS: Array<{
  id: string;
  label: string;
  subtitle: string;
  icon: React.ReactNode;
  activeColor: string;
  gradient: string;
}> = [
  {
    id: 'wind_speed_10m',
    label: 'Wind',
    subtitle: 'Streamlines & Speed',
    icon: <Wind style={{ width: '18px', height: '18px' }} />,
    activeColor: '#34d399',
    gradient: 'linear-gradient(135deg, rgba(52, 211, 153, 0.35) 0%, rgba(16, 185, 129, 0.2) 100%)',
  },
  {
    id: 'precipitation',
    label: 'Rain, thunder',
    subtitle: 'Precipitation mm/h',
    icon: <CloudRain style={{ width: '18px', height: '18px' }} />,
    activeColor: '#60a5fa',
    gradient: 'linear-gradient(135deg, rgba(96, 165, 250, 0.35) 0%, rgba(37, 99, 235, 0.2) 100%)',
  },
  {
    id: 'temperature_2m',
    label: 'Temperature',
    subtitle: '2m Surface Temp °C',
    icon: <Thermometer style={{ width: '18px', height: '18px' }} />,
    activeColor: '#f97316',
    gradient: 'linear-gradient(135deg, rgba(249, 115, 22, 0.35) 0%, rgba(239, 68, 68, 0.2) 100%)',
  },
  {
    id: 'cloud_cover',
    label: 'Clouds',
    subtitle: 'Total Cloud Cover %',
    icon: <Cloud style={{ width: '18px', height: '18px' }} />,
    activeColor: '#cbd5e1',
    gradient: 'linear-gradient(135deg, rgba(203, 213, 225, 0.35) 0%, rgba(148, 163, 184, 0.2) 100%)',
  },
  {
    id: 'relative_humidity_2m',
    label: 'Humidity',
    subtitle: 'Relative Humidity %',
    icon: <Droplets style={{ width: '18px', height: '18px' }} />,
    activeColor: '#38bdf8',
    gradient: 'linear-gradient(135deg, rgba(56, 189, 248, 0.35) 0%, rgba(2, 132, 199, 0.2) 100%)',
  },
  {
    id: 'snow_depth',
    label: 'Snow depth',
    subtitle: 'Snow cover cm',
    icon: <Snowflake style={{ width: '18px', height: '18px' }} />,
    activeColor: '#a5f3fc',
    gradient: 'linear-gradient(135deg, rgba(165, 243, 252, 0.35) 0%, rgba(56, 189, 248, 0.2) 100%)',
  },
];

export const WeatherLayerControl: React.FC<WeatherLayerControlProps> = ({
  variables: _variables,
  activeVariable,
  isLayerVisible,
  opacity,
  basemapStyle,
  isLegendVisible = true,
  onSelectVariable,
  onToggleVisibility,
  onOpacityChange,
  onBasemapChange,
  onToggleLegend,
  onResetOpacity,
}) => {
  const [isCollapsed, setIsCollapsed] = useState<boolean>(false);
  const [showSettings, setShowSettings] = useState<boolean>(false);

  return (
    <div
      style={{
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'flex-end',
        gap: '8px',
        userSelect: 'none',
      }}
    >
      {/* Floating Right Dock Container */}
      <div
        className="glass-panel"
        style={{
          width: isCollapsed ? '52px' : '230px',
          borderRadius: '16px',
          background: 'rgba(15, 23, 42, 0.88)',
          backdropFilter: 'blur(24px) saturate(180%)',
          WebkitBackdropFilter: 'blur(24px) saturate(180%)',
          boxShadow: '0 16px 36px -4px rgba(0, 0, 0, 0.75), 0 0 0 1px rgba(255, 255, 255, 0.1)',
          padding: isCollapsed ? '10px 6px' : '12px',
          transition: 'width 0.25s cubic-bezier(0.16, 1, 0.3, 1), padding 0.25s ease',
          display: 'flex',
          flexDirection: 'column',
          gap: '6px',
        }}
      >
        {/* Header / Collapse Toggle */}
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: isCollapsed ? 'center' : 'space-between',
            paddingBottom: '8px',
            borderBottom: '1px solid rgba(255, 255, 255, 0.08)',
            marginBottom: '4px',
          }}
        >
          {!isCollapsed && (
            <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
              <Layers style={{ width: '15px', height: '15px', color: '#38bdf8' }} />
              <span
                style={{
                  fontSize: '11px',
                  fontWeight: 700,
                  textTransform: 'uppercase',
                  letterSpacing: '0.08em',
                  color: '#94a3b8',
                }}
              >
                Weather Layers
              </span>
            </div>
          )}

          <div style={{ display: 'flex', alignItems: 'center', gap: '4px' }}>
            {!isCollapsed && (
              <button
                onClick={() => setShowSettings(!showSettings)}
                style={{
                  background: showSettings ? 'rgba(56, 189, 248, 0.2)' : 'transparent',
                  border: showSettings ? '1px solid rgba(56, 189, 248, 0.4)' : 'none',
                  borderRadius: '6px',
                  padding: '4px',
                  color: showSettings ? '#38bdf8' : '#94a3b8',
                  cursor: 'pointer',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                }}
                title="Layer & Map Options"
              >
                <Sliders style={{ width: '13px', height: '13px' }} />
              </button>
            )}

            <button
              onClick={() => setIsCollapsed(!isCollapsed)}
              style={{
                background: 'rgba(255, 255, 255, 0.06)',
                border: '1px solid rgba(255, 255, 255, 0.1)',
                borderRadius: '6px',
                padding: '4px',
                color: '#e2e8f0',
                cursor: 'pointer',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                transition: 'all 0.15s ease',
              }}
              title={isCollapsed ? 'Expand Layer Menu' : 'Collapse Layer Menu'}
            >
              {isCollapsed ? (
                <ChevronLeft style={{ width: '14px', height: '14px' }} />
              ) : (
                <ChevronRight style={{ width: '14px', height: '14px' }} />
              )}
            </button>
          </div>
        </div>

        {/* Floating Vertical Weather Layers Dock */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
          {LAYER_ITEMS.map((item) => {
            const isActive = activeVariable === item.id;
            return (
              <button
                key={item.id}
                onClick={() => onSelectVariable(isActive ? '' : item.id)}
                title={`${item.label} - ${item.subtitle}`}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: isCollapsed ? '0' : '10px',
                  justifyContent: isCollapsed ? 'center' : 'flex-start',
                  padding: isCollapsed ? '8px 0' : '8px 10px',
                  borderRadius: '10px',
                  background: isActive ? item.gradient : 'rgba(255, 255, 255, 0.03)',
                  border: isActive
                    ? `1px solid ${item.activeColor}80`
                    : '1px solid rgba(255, 255, 255, 0.05)',
                  color: isActive ? '#ffffff' : '#cbd5e1',
                  cursor: 'pointer',
                  transition: 'all 0.18s cubic-bezier(0.16, 1, 0.3, 1)',
                  boxShadow: isActive ? `0 0 14px ${item.activeColor}30` : 'none',
                  width: '100%',
                  textAlign: 'left',
                }}
              >
                {/* Circular Icon Badge */}
                <div
                  style={{
                    width: '30px',
                    height: '30px',
                    borderRadius: '50%',
                    background: isActive ? item.activeColor : 'rgba(255, 255, 255, 0.08)',
                    color: isActive ? '#0f172a' : item.activeColor,
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    flexShrink: 0,
                    boxShadow: isActive ? `0 0 10px ${item.activeColor}70` : 'none',
                    transition: 'all 0.18s ease',
                  }}
                >
                  {item.icon}
                </div>

                {!isCollapsed && (
                  <div style={{ display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
                    <span
                      style={{
                        fontSize: '12px',
                        fontWeight: isActive ? 700 : 600,
                        color: isActive ? '#ffffff' : '#e2e8f0',
                        lineHeight: 1.2,
                        whiteSpace: 'nowrap',
                      }}
                    >
                      {item.label}
                    </span>
                    <span
                      style={{
                        fontSize: '10px',
                        color: isActive ? item.activeColor : '#94a3b8',
                        lineHeight: 1.2,
                        whiteSpace: 'nowrap',
                      }}
                    >
                      {item.subtitle}
                    </span>
                  </div>
                )}
              </button>
            );
          })}
        </div>

        {/* Expandable Settings Drawer (Opacity, Toggles & Basemaps) */}
        {!isCollapsed && showSettings && (
          <div
            style={{
              marginTop: '6px',
              paddingTop: '8px',
              borderTop: '1px solid rgba(255, 255, 255, 0.08)',
              display: 'flex',
              flexDirection: 'column',
              gap: '10px',
            }}
          >
            {/* Active Layer Header with Visibility & Legend Toggles */}
            {activeVariable && (
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  background: 'rgba(255, 255, 255, 0.04)',
                  padding: '5px 8px',
                  borderRadius: '7px',
                  border: '1px solid rgba(255, 255, 255, 0.07)',
                }}
              >
                <span
                  style={{
                    fontSize: '11px',
                    fontWeight: 700,
                    color: '#e2e8f0',
                    display: 'flex',
                    alignItems: 'center',
                    gap: '5px',
                  }}
                >
                  {activeVariable === 'cloud_cover' ? (
                    <>
                      <Cloud style={{ width: '13px', height: '13px', color: '#38bdf8' }} />
                      <span>Cloud Controls</span>
                    </>
                  ) : activeVariable === 'snow_depth' ? (
                    <>
                      <Snowflake style={{ width: '13px', height: '13px', color: '#a5f3fc' }} />
                      <span>Snow Controls</span>
                    </>
                  ) : (
                    <span>Layer Controls</span>
                  )}
                </span>

                <div style={{ display: 'flex', alignItems: 'center', gap: '4px' }}>
                  {/* Layer Visibility Toggle */}
                  <button
                    onClick={onToggleVisibility}
                    style={{
                      padding: '3px 6px',
                      borderRadius: '5px',
                      fontSize: '10px',
                      fontWeight: 600,
                      display: 'inline-flex',
                      alignItems: 'center',
                      gap: '3px',
                      background: isLayerVisible ? 'rgba(56, 189, 248, 0.18)' : 'rgba(239, 68, 68, 0.15)',
                      border: isLayerVisible ? '1px solid rgba(56, 189, 248, 0.4)' : '1px solid rgba(239, 68, 68, 0.4)',
                      color: isLayerVisible ? '#38bdf8' : '#f87171',
                      cursor: 'pointer',
                      transition: 'all 0.15s ease',
                    }}
                    title={isLayerVisible ? 'Hide Layer Overlay' : 'Show Layer Overlay'}
                  >
                    {isLayerVisible ? (
                      <>
                        <Eye style={{ width: '11px', height: '11px' }} />
                        <span>Visible</span>
                      </>
                    ) : (
                      <>
                        <EyeOff style={{ width: '11px', height: '11px' }} />
                        <span>Hidden</span>
                      </>
                    )}
                  </button>

                  {/* Legend Visibility Toggle */}
                  {onToggleLegend && (
                    <button
                      onClick={onToggleLegend}
                      style={{
                        padding: '3px 6px',
                        borderRadius: '5px',
                        fontSize: '10px',
                        fontWeight: 600,
                        display: 'inline-flex',
                        alignItems: 'center',
                        gap: '3px',
                        background: isLegendVisible ? 'rgba(34, 197, 94, 0.18)' : 'rgba(255, 255, 255, 0.05)',
                        border: isLegendVisible ? '1px solid rgba(34, 197, 94, 0.4)' : '1px solid rgba(255, 255, 255, 0.1)',
                        color: isLegendVisible ? '#4ade80' : '#94a3b8',
                        cursor: 'pointer',
                        transition: 'all 0.15s ease',
                      }}
                      title={isLegendVisible ? 'Hide Legend Panel' : 'Show Legend Panel'}
                    >
                      <Layers style={{ width: '11px', height: '11px' }} />
                      <span>Legend</span>
                    </button>
                  )}
                </div>
              </div>
            )}

            {/* Opacity Slider with Real-time Readout and Reset Option */}
            <div>
              <div
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  marginBottom: '4px',
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                  <span style={{ fontSize: '11px', color: '#94a3b8', fontWeight: 600 }}>
                    {activeVariable === 'cloud_cover' ? 'Cloud Opacity' : 'Layer Opacity'}
                  </span>
                  {/* Reset Opacity Option */}
                  {onResetOpacity && (
                    <button
                      onClick={onResetOpacity}
                      style={{
                        background: 'rgba(56, 189, 248, 0.1)',
                        border: '1px solid rgba(56, 189, 248, 0.25)',
                        padding: '1px 5px',
                        borderRadius: '4px',
                        color: '#38bdf8',
                        fontSize: '9px',
                        fontWeight: 700,
                        cursor: 'pointer',
                        display: 'inline-flex',
                        alignItems: 'center',
                        gap: '2px',
                        transition: 'all 0.15s ease',
                      }}
                      title={activeVariable === 'cloud_cover' ? 'Reset to optimal default (60%)' : 'Reset to default (65%)'}
                    >
                      <RotateCcw style={{ width: '8px', height: '8px' }} />
                      <span>Reset</span>
                    </button>
                  )}
                </div>
                <span
                  style={{
                    fontSize: '11px',
                    color: '#38bdf8',
                    fontFamily: 'var(--font-mono)',
                    fontWeight: 700,
                  }}
                >
                  {Math.round(opacity * 100)}%
                </span>
              </div>
              <input
                type="range"
                min="0.1"
                max="1.0"
                step="0.05"
                value={opacity}
                onChange={(e) => onOpacityChange(parseFloat(e.target.value))}
                style={{
                  width: '100%',
                  height: '4px',
                  borderRadius: '2px',
                  background: `linear-gradient(to right, #38bdf8 0%, #38bdf8 ${opacity * 100}%, rgba(255,255,255,0.15) ${opacity * 100}%, rgba(255,255,255,0.15) 100%)`,
                  cursor: 'pointer',
                }}
                title="Adjust layer transparency over satellite basemap"
              />
            </div>

            {/* Basemap Toggle */}
            <div>
              <span
                style={{
                  fontSize: '10px',
                  textTransform: 'uppercase',
                  letterSpacing: '0.06em',
                  color: '#94a3b8',
                  fontWeight: 700,
                  display: 'block',
                  marginBottom: '4px',
                }}
              >
                Basemap
              </span>
              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: '1fr 1fr',
                  gap: '4px',
                  background: 'rgba(0, 0, 0, 0.35)',
                  padding: '2px',
                  borderRadius: '8px',
                }}
              >
                <button
                  onClick={() => onBasemapChange('satellite')}
                  style={{
                    padding: '5px 8px',
                    borderRadius: '6px',
                    fontSize: '11px',
                    fontWeight: basemapStyle === 'satellite' ? 700 : 500,
                    background:
                      basemapStyle === 'satellite'
                        ? 'rgba(56, 189, 248, 0.25)'
                        : 'transparent',
                    color: basemapStyle === 'satellite' ? '#38bdf8' : '#94a3b8',
                    border:
                      basemapStyle === 'satellite'
                        ? '1px solid rgba(56, 189, 248, 0.4)'
                        : 'none',
                    cursor: 'pointer',
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    gap: '4px',
                  }}
                >
                  <Satellite style={{ width: '12px', height: '12px' }} />
                  Satellite
                </button>
                <button
                  onClick={() => onBasemapChange('osm')}
                  style={{
                    padding: '5px 8px',
                    borderRadius: '6px',
                    fontSize: '11px',
                    fontWeight: basemapStyle === 'osm' ? 700 : 500,
                    background:
                      basemapStyle === 'osm' ? 'rgba(56, 189, 248, 0.25)' : 'transparent',
                    color: basemapStyle === 'osm' ? '#38bdf8' : '#94a3b8',
                    border:
                      basemapStyle === 'osm' ? '1px solid rgba(56, 189, 248, 0.4)' : 'none',
                    cursor: 'pointer',
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    gap: '4px',
                  }}
                >
                  <MapIcon style={{ width: '12px', height: '12px' }} />
                  Standard
                </button>
              </div>
            </div>

            {/* Visibility On/Off */}
            <button
              onClick={onToggleVisibility}
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                gap: '6px',
                padding: '6px',
                borderRadius: '8px',
                fontSize: '11px',
                fontWeight: 600,
                background: isLayerVisible
                  ? 'rgba(56, 189, 248, 0.15)'
                  : 'rgba(255, 255, 255, 0.05)',
                color: isLayerVisible ? '#38bdf8' : '#94a3b8',
                border: isLayerVisible
                  ? '1px solid rgba(56, 189, 248, 0.35)'
                  : '1px solid rgba(255, 255, 255, 0.1)',
                cursor: 'pointer',
              }}
            >
              {isLayerVisible ? (
                <>
                  <Eye style={{ width: '13px', height: '13px' }} />
                  <span>Overlay Visible</span>
                </>
              ) : (
                <>
                  <EyeOff style={{ width: '13px', height: '13px' }} />
                  <span>Overlay Hidden</span>
                </>
              )}
            </button>
          </div>
        )}
      </div>
    </div>
  );
};
