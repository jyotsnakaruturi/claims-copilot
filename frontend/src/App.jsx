import { Navigate, NavLink, Outlet, Route, Routes, useNavigate } from 'react-router-dom'
import { useAuth } from './auth'
import { useApi } from './components'
import { ROLE_HOME } from './format'
import Login from './pages/Login'
import ChoosePassword from './pages/ChoosePassword'
import Notifications from './pages/Notifications'
import MyClaims from './pages/customer/MyClaims'
import NewClaim from './pages/customer/NewClaim'
import ClaimView from './pages/customer/ClaimView'
import Assistant from './pages/customer/Assistant'
import Queue from './pages/review/Queue'
import Review from './pages/review/Review'
import PolicyAsk from './pages/review/PolicyAsk'
import Reports from './pages/manager/Reports'
import Users from './pages/admin/Users'
import AuditLog from './pages/admin/AuditLog'
import Settings from './pages/admin/Settings'
import Jobs from './pages/admin/Jobs'

const NAV = {
  customer: [['/claims', 'My claims'], ['/claims/new', 'New claim'], ['/assistant', 'Ask the assistant']],
  approver: [['/review', 'Review queue'], ['/policy', 'Policy wording']],
  manager: [['/review', 'Review queue'], ['/reports', 'Reports'], ['/policy', 'Policy wording'], ['/admin/audit', 'Activity'], ['/admin/jobs', 'Jobs']],
  admin: [['/admin/users', 'Users'], ['/admin/settings', 'Rules'], ['/admin/audit', 'Activity'], ['/admin/jobs', 'Jobs'], ['/reports', 'Reports']],
}

function Layout() {
  const { user, logout } = useAuth()
  const navigate = useNavigate()
  const { data: notes } = useApi('/notifications', { poll: 20000 })
  const unread = (notes || []).filter(n => !n.is_read).length

  return (
    <div className="shell">
      <header className="topbar">
        <div className="topbar-inner">
          <NavLink to={ROLE_HOME[user.role]} className="brand">
            <span className="brand-mark" aria-hidden="true">✓</span> Claims Copilot
          </NavLink>
          <nav className="nav" aria-label="Main">
            {NAV[user.role].map(([to, label]) => (
              <NavLink key={to} to={to} end={to === '/claims' || to === '/review'}>{label}</NavLink>
            ))}
          </nav>
          <div className="topbar-right">
            <NavLink to="/notifications" className="bell" aria-label={`Notifications, ${unread} unread`}>
              <span aria-hidden="true">🔔</span>{unread > 0 && <span className="bell-count">{unread}</span>}
            </NavLink>
            <div className="who">
              <strong>{user.full_name}</strong>
              <span>{user.role}{user.approval_limit ? ` · up to ₹${Number(user.approval_limit).toLocaleString('en-IN')}` : ''}</span>
            </div>
            <button className="btn btn-ghost" onClick={() => { logout(); navigate('/login') }}>Log out</button>
          </div>
        </div>
      </header>
      <main className="page"><Outlet /></main>
    </div>
  )
}

function RequireRole({ roles, children }) {
  const { user } = useAuth()
  if (!user) return <Navigate to="/login" replace />
  if (user.must_change_password) return <Navigate to="/password" replace />
  if (roles && !roles.includes(user.role)) return <Navigate to={ROLE_HOME[user.role]} replace />
  return children
}

export default function App() {
  const { user } = useAuth()
  const only = (roles, el) => <RequireRole roles={roles}>{el}</RequireRole>
  return (
    <Routes>
      <Route path="/login" element={user ? <Navigate to={ROLE_HOME[user.role]} replace /> : <Login />} />
      <Route path="/password" element={user?.must_change_password ? <ChoosePassword /> : <Navigate to={user ? ROLE_HOME[user.role] : '/login'} replace />} />
      <Route element={only(null, <Layout />)}>
        <Route path="/claims" element={only(['customer'], <MyClaims />)} />
        <Route path="/claims/new" element={only(['customer'], <NewClaim />)} />
        <Route path="/claims/:id" element={only(['customer'], <ClaimView />)} />
        <Route path="/assistant" element={only(['customer'], <Assistant />)} />
        <Route path="/review" element={only(['approver', 'manager'], <Queue />)} />
        <Route path="/review/:id" element={only(['approver', 'manager'], <Review />)} />
        <Route path="/policy" element={only(['approver', 'manager'], <PolicyAsk />)} />
        <Route path="/reports" element={only(['manager', 'admin'], <Reports />)} />
        <Route path="/admin/users" element={only(['admin'], <Users />)} />
        <Route path="/admin/settings" element={only(['admin'], <Settings />)} />
        <Route path="/admin/audit" element={only(['admin', 'manager'], <AuditLog />)} />
        <Route path="/admin/jobs" element={only(['admin', 'manager'], <Jobs />)} />
        <Route path="/notifications" element={<Notifications />} />
      </Route>
      <Route path="*" element={<Navigate to={user ? ROLE_HOME[user.role] : '/login'} replace />} />
    </Routes>
  )
}
