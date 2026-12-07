import { Navigate, Route, Routes, useLocation } from 'react-router-dom'
import { useAuth } from './auth'
import Layout from './components/Layout'
import Login from './pages/Login'
import Dashboard from './pages/Dashboard'
import Schedule from './pages/Schedule'
import Commitments from './pages/Commitments'
import Leave from './pages/Leave'
import LeaveDetail from './pages/LeaveDetail'
import LeaveReview from './pages/LeaveReview'
import Payroll from './pages/Payroll'
import Swaps from './pages/Swaps'
import SwapDetail from './pages/SwapDetail'
import Review from './pages/Review'
import Site from './pages/Site'
import Trace from './pages/Trace'
import type { ReactNode } from 'react'

function Guard({ children }: { children: ReactNode }) {
  const { employee } = useAuth()
  const loc = useLocation()
  if (!employee) return <Navigate to="/login" state={{ from: loc.pathname }} replace />
  return <Layout>{children}</Layout>
}

export default function App() {
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route path="/" element={<Guard><Dashboard /></Guard>} />
      <Route path="/schedule" element={<Guard><Schedule /></Guard>} />
      <Route path="/commitments" element={<Guard><Commitments /></Guard>} />
      <Route path="/leave" element={<Guard><Leave /></Guard>} />
      <Route path="/leave-review" element={<Guard><LeaveReview /></Guard>} />
      <Route path="/leave/:id" element={<Guard><LeaveDetail /></Guard>} />
      <Route path="/payroll" element={<Guard><Payroll /></Guard>} />
      <Route path="/swaps" element={<Guard><Swaps /></Guard>} />
      <Route path="/swaps/:id" element={<Guard><SwapDetail /></Guard>} />
      <Route path="/review" element={<Guard><Review /></Guard>} />
      <Route path="/site" element={<Guard><Site /></Guard>} />
      <Route path="/trace" element={<Guard><Trace /></Guard>} />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  )
}
