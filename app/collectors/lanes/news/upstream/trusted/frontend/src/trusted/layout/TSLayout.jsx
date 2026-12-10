import React from 'react'
import { Outlet } from 'react-router-dom'
import TSSidebar from './TSSidebar'
import TSTopBar from './TSTopBar'

export default function TSLayout() {
  return (
    <div className="app-container">
      <TSSidebar />
      <main className="main-content">
        <TSTopBar />
        <Outlet />
      </main>
    </div>
  )
}
