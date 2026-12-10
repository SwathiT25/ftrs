// react-router's Link / NavLink / Navigate / useNavigate / useLocation, rebased onto the News Monitoring mount point (see routes.js),
// so the ported screens keep writing the paths they were written with ("/satp/today"), including the ones the API sends back.
import { forwardRef } from 'react'
import {
  Link as RLink, NavLink as RNavLink, Navigate as RNavigate,
  useNavigate as useRNavigate, useLocation as useRLocation,
} from 'react-router-dom'
import { newsPath, stripNewsBase } from './routes'

function rebase(to) {
  if (typeof to === 'string') return newsPath(to)
  if (to && typeof to.pathname === 'string') return { ...to, pathname: newsPath(to.pathname) }
  return to
}

export const Link = forwardRef(function Link({ to, ...rest }, ref) {
  return <RLink ref={ref} to={rebase(to)} {...rest} />
})

export const NavLink = forwardRef(function NavLink({ to, ...rest }, ref) {
  return <RNavLink ref={ref} to={rebase(to)} {...rest} />
})

export function Navigate({ to, ...rest }) {
  return <RNavigate to={rebase(to)} {...rest} />
}

export function useNavigate() {
  const navigate = useRNavigate()
  return (to, options) => (typeof to === 'number' ? navigate(to) : navigate(rebase(to), options))
}

/** Like useLocation, but pathname is relative to the News Monitoring mount point ("/satp/today"). */
export function useLocation() {
  const loc = useRLocation()
  return { ...loc, pathname: stripNewsBase(loc.pathname) }
}
