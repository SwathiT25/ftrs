import React from 'react'

export default function ChartCard({ title, children }) {
  return (
    <div className="ts-chart-card">
      <h3>{title}</h3>
      {children}
    </div>
  )
}
