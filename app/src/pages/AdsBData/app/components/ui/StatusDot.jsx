const STATUS_COLORS = {
  normal: '#22c55e',
  watch: '#f59e0b',
  anomaly: '#ef4444',
};

export default function StatusDot({ status }) {
  const color = STATUS_COLORS[status] ?? STATUS_COLORS.normal;
  return (
    <span
      className={`inline-block w-2 h-2 rounded-full flex-shrink-0 ${status === 'anomaly' ? 'anomaly-blink' : ''}`}
      style={{ backgroundColor: color }}
    />
  );
}
