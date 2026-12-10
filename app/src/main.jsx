import { BrowserRouter } from 'react-router-dom'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import AppRouter from './router'
import { AuthProvider } from './auth/AuthContext'

// Resolve the stored preference before any React screen (including login) paints.
let initialTheme = 'dark'
try {
  const storedTheme = localStorage.getItem('intel_ops_theme')
  if (storedTheme === 'dark' || storedTheme === 'light') initialTheme = storedTheme
} catch { /* blocked storage keeps the default theme */ }
document.documentElement.setAttribute('data-theme', initialTheme)

// AuthProvider sits inside BrowserRouter: it and ProtectedRoute both use
// router hooks, which throw outside a router context.
createRoot(document.getElementById('root')).render(
  <StrictMode>
    <BrowserRouter>
      <AuthProvider>
        <AppRouter />
      </AuthProvider>
    </BrowserRouter>
  </StrictMode>,
)
