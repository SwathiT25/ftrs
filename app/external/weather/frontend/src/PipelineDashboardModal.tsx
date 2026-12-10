import React, { useEffect, useState, useCallback } from 'react';
import { X, RefreshCw, Activity, Database, HardDrive, DownloadCloud } from 'lucide-react';

interface PipelineDashboardModalProps {
  isOpen: boolean;
  apiBaseUrl: string;
  onClose: () => void;
}

interface DashboardData {
  mode: string;
  scheduler: {
    is_running: boolean;
    sync_in_progress: boolean;
    last_sync_cycle: string;
    last_sync_time: string;
    interval_seconds: number;
  };
  download: {
    cycle: string | null;
    status: string;
    total_hours: number;
    completed: number;
    failed: number;
    in_progress: number;
    percent: number;
    bytes_downloaded: number;
    retries: number;
    hours: Record<string, string>;
  };
  storage: {
    raw_grib_gb: number;
    cache_gb: number;
    disk_free_gb: number;
    disk_total_gb: number;
    cycles_on_disk: Array<{ cycle: string; files: number }>;
  };
  database: {
    connected: boolean;
    rasters: number;
    isobars: number;
    forecasts: number;
    error?: string;
  };
  logs: string[];
}

export const PipelineDashboardModal: React.FC<PipelineDashboardModalProps> = ({
  isOpen,
  apiBaseUrl,
  onClose,
}) => {
  const [data, setData] = useState<DashboardData | null>(null);
  const [loading, setLoading] = useState(false);

  const fetchDashboard = useCallback(async () => {
    try {
      const res = await fetch(`${apiBaseUrl}/api/pipeline/dashboard/data`);
      if (res.ok) {
        setData(await res.json());
      }
    } catch {
      // ignore transient network errors
    }
  }, [apiBaseUrl]);

  useEffect(() => {
    if (!isOpen) return;
    fetchDashboard();
    const timer = setInterval(fetchDashboard, 5000);
    return () => clearInterval(timer);
  }, [isOpen, fetchDashboard]);

  const triggerSync = async (force: boolean) => {
    setLoading(true);
    try {
      await fetch(`${apiBaseUrl}/api/pipeline/sync?force=${force}`, { method: 'POST' });
      await fetchDashboard();
    } finally {
      setLoading(false);
    }
  };

  if (!isOpen) return null;

  const dl = data?.download;
  const sc = data?.scheduler;
  const db = data?.database;
  const st = data?.storage;
  const mb = ((dl?.bytes_downloaded || 0) / (1024 * 1024)).toFixed(1);
  const hourKeys = Object.keys(dl?.hours || {}).sort();

  return (
    <div
      style={{
        position: 'fixed',
        inset: 0,
        zIndex: 50,
        background: 'rgba(2, 6, 23, 0.78)',
        backdropFilter: 'blur(6px)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: '20px',
      }}
      onClick={onClose}
    >
      <div
        style={{
          width: '100%',
          maxWidth: '1040px',
          maxHeight: '90vh',
          overflowY: 'auto',
          background: '#0b1120',
          border: '1px solid rgba(56, 189, 248, 0.3)',
          borderRadius: '14px',
          padding: '20px',
          color: '#e2e8f0',
          boxShadow: '0 20px 50px rgba(0, 0, 0, 0.6)',
        }}
        onClick={(e) => e.stopPropagation()}
      >
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            marginBottom: '16px',
            flexWrap: 'wrap',
            gap: '10px',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
            <Activity style={{ width: '20px', height: '20px', color: '#38bdf8' }} />
            <h2 style={{ margin: 0, fontSize: '17px', fontWeight: 700, color: '#f8fafc' }}>
              Data Download &amp; Pipeline Health
            </h2>
            <span
              style={{
                padding: '2px 8px',
                borderRadius: '999px',
                fontSize: '11px',
                fontWeight: 700,
                background: data?.mode === 'online' ? '#14532d' : '#78350f',
                color: data?.mode === 'online' ? '#86efac' : '#fde68a',
              }}
            >
              {(data?.mode || 'loading').toUpperCase()}
            </span>
          </div>

          <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
            <button
              onClick={() => triggerSync(false)}
              disabled={loading}
              className="btn-action"
              style={{ padding: '6px 12px', fontSize: '12px', borderRadius: '8px' }}
            >
              Sync Latest
            </button>
            <button
              onClick={() => triggerSync(true)}
              disabled={loading}
              className="btn-action"
              style={{
                padding: '6px 12px',
                fontSize: '12px',
                borderRadius: '8px',
                background: '#334155',
              }}
            >
              Force Re-Sync
            </button>
            <button
              onClick={fetchDashboard}
              className="btn-action"
              style={{
                padding: '6px 10px',
                fontSize: '12px',
                borderRadius: '8px',
                background: '#1e293b',
              }}
              title="Refresh Now"
            >
              <RefreshCw style={{ width: '13px', height: '13px' }} />
            </button>
            <button
              onClick={onClose}
              style={{
                background: '#1e293b',
                color: '#cbd5e1',
                border: '1px solid #334155',
                borderRadius: '8px',
                padding: '6px',
                cursor: 'pointer',
              }}
            >
              <X style={{ width: '16px', height: '16px' }} />
            </button>
          </div>
        </div>

        {/* 4 Summary Cards */}
        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))',
            gap: '12px',
            marginBottom: '14px',
          }}
        >
          <div style={{ background: '#111827', border: '1px solid #1e293b', borderRadius: '10px', padding: '12px' }}>
            <div style={{ fontSize: '11px', color: '#94a3b8', marginBottom: '6px', display: 'flex', gap: '6px', alignItems: 'center' }}>
              <Activity style={{ width: '13px', height: '13px' }} /> SCHEDULER
            </div>
            <div style={{ fontSize: '18px', fontWeight: 700, marginBottom: '4px' }}>
              {sc?.sync_in_progress ? 'SYNCING' : sc?.is_running ? 'ACTIVE' : 'IDLE / OFFLINE'}
            </div>
            <div style={{ fontSize: '11px', color: '#94a3b8', lineHeight: 1.5 }}>
              Last Cycle: <b style={{ color: '#e2e8f0' }}>{sc?.last_sync_cycle || 'none'}</b>
              <br />
              Interval: {sc?.interval_seconds || 0}s
            </div>
          </div>

          <div style={{ background: '#111827', border: '1px solid #1e293b', borderRadius: '10px', padding: '12px' }}>
            <div style={{ fontSize: '11px', color: '#94a3b8', marginBottom: '6px', display: 'flex', gap: '6px', alignItems: 'center' }}>
              <DownloadCloud style={{ width: '13px', height: '13px' }} /> DOWNLOAD PROGRESS
            </div>
            <div style={{ fontSize: '18px', fontWeight: 700, marginBottom: '6px' }}>
              {dl?.percent ?? 0}% ({dl?.status || 'idle'})
            </div>
            <div style={{ width: '100%', height: '8px', background: '#1e293b', borderRadius: '999px', overflow: 'hidden', marginBottom: '6px' }}>
              <div
                style={{
                  width: `${dl?.percent ?? 0}%`,
                  height: '100%',
                  background: 'linear-gradient(90deg, #0ea5e9, #22c55e)',
                }}
              />
            </div>
            <div style={{ fontSize: '11px', color: '#94a3b8' }}>
              {dl?.completed || 0}/{dl?.total_hours || 0} • Failed: {dl?.failed || 0} • Retries: {dl?.retries || 0} • {mb} MB
            </div>
          </div>

          <div style={{ background: '#111827', border: '1px solid #1e293b', borderRadius: '10px', padding: '12px' }}>
            <div style={{ fontSize: '11px', color: '#94a3b8', marginBottom: '6px', display: 'flex', gap: '6px', alignItems: 'center' }}>
              <Database style={{ width: '13px', height: '13px' }} /> SHAKTIDB / POSTGIS
            </div>
            <div style={{ fontSize: '18px', fontWeight: 700, marginBottom: '4px', color: db?.connected ? '#86efac' : '#fca5a5' }}>
              {db?.connected ? 'CONNECTED' : 'ERROR'}
            </div>
            <div style={{ fontSize: '11px', color: '#94a3b8', lineHeight: 1.5 }}>
              Rasters: <b style={{ color: '#e2e8f0' }}>{db?.rasters ?? 0}</b>
              <br />
              Isobars: <b style={{ color: '#e2e8f0' }}>{db?.isobars ?? 0}</b> • Forecasts: <b style={{ color: '#e2e8f0' }}>{db?.forecasts ?? 0}</b>
            </div>
          </div>

          <div style={{ background: '#111827', border: '1px solid #1e293b', borderRadius: '10px', padding: '12px' }}>
            <div style={{ fontSize: '11px', color: '#94a3b8', marginBottom: '6px', display: 'flex', gap: '6px', alignItems: 'center' }}>
              <HardDrive style={{ width: '13px', height: '13px' }} /> STORAGE &amp; DISK
            </div>
            <div style={{ fontSize: '18px', fontWeight: 700, marginBottom: '4px' }}>
              {st?.disk_free_gb ?? 0} GB Free
            </div>
            <div style={{ fontSize: '11px', color: '#94a3b8', lineHeight: 1.5 }}>
              raw_grib: <b style={{ color: '#e2e8f0' }}>{st?.raw_grib_gb ?? 0} GB</b> • cache: <b style={{ color: '#e2e8f0' }}>{st?.cache_gb ?? 0} GB</b>
              <br />
              Total: {st?.disk_total_gb ?? 0} GB
            </div>
          </div>
        </div>

        {/* Cycles & Forecast Horizon Grid */}
        <div style={{ background: '#111827', border: '1px solid #1e293b', borderRadius: '10px', padding: '12px', marginBottom: '14px' }}>
          <div style={{ fontSize: '11px', color: '#94a3b8', marginBottom: '6px', fontWeight: 600 }}>
            RECENT GRIB CYCLES ON DISK
          </div>
          <div style={{ fontSize: '12px', color: '#cbd5e1', marginBottom: hourKeys.length ? '10px' : 0 }}>
            {st?.cycles_on_disk?.map((c) => `${c.cycle} (${c.files} files)`).join(' • ') || 'No cycles found'}
          </div>
          {hourKeys.length > 0 && (
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '3px' }}>
              {hourKeys.map((k) => {
                const status = dl?.hours[k];
                const bg =
                  status === 'completed' ? '#166534' : status === 'downloading' ? '#0284c7' : status === 'failed' ? '#991b1b' : '#1e293b';
                return (
                  <span
                    key={k}
                    style={{
                      width: '26px',
                      height: '18px',
                      fontSize: '9px',
                      display: 'inline-flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      borderRadius: '3px',
                      background: bg,
                      color: '#f8fafc',
                    }}
                  >
                    {k.replace('f', '')}
                  </span>
                );
              })}
            </div>
          )}
        </div>

        {/* Recent Logs */}
        <div style={{ background: '#111827', border: '1px solid #1e293b', borderRadius: '10px', padding: '12px' }}>
          <div style={{ fontSize: '11px', color: '#94a3b8', marginBottom: '6px', fontWeight: 600 }}>
            RECENT PIPELINE LOGS
          </div>
          <pre
            style={{
              background: '#020617',
              border: '1px solid #1e293b',
              borderRadius: '8px',
              padding: '10px',
              fontSize: '11px',
              color: '#cbd5e1',
              maxHeight: '220px',
              overflowY: 'auto',
              whiteSpace: 'pre-wrap',
              margin: 0,
            }}
          >
            {(data?.logs || []).join('\n') || 'No logs yet.'}
          </pre>
        </div>
      </div>
    </div>
  );
};
