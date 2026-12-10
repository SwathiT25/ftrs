import React from 'react'
import ReactDOM from 'react-dom/client'
import { BrowserRouter, Routes, Route } from 'react-router-dom'
import TrustedSourcesApp from './trusted/TrustedSourcesApp'

// The root application URL directly opens TrustedSourcesApp.
// Both / and /ts/* routes render TrustedSourcesApp with no redirects.
ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <BrowserRouter>
      <Routes>
        <Route path="/ts/*" element={<TrustedSourcesApp />} />
        <Route path="/*" element={<TrustedSourcesApp />} />
      </Routes>
    </BrowserRouter>
  </React.StrictMode>,
)
