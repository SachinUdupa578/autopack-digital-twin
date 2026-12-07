import { useState, useEffect, useCallback, useMemo } from 'react'
import { User, onAuthStateChanged } from 'firebase/auth'
import { auth } from './firebase'
import { apiFetch, buildGuestHeaders } from './api/client'
import AuthModal from './components/AuthModal'
import {
  AvailabilityCheckResult,
  CatalogueProduct,
  CustomerNotification,
  CustomerOrder,
  GuestCredentials,
} from './types'

type CustomerRoute = 'home' | 'products' | 'product-detail' | 'cart' | 'checkout' | 'orders' | 'account'

const GUEST_STORAGE_KEY = 'autopack_guest_session_v1'

const STATUS_STEPS = ['Order Placed', 'Accepted', 'In Production', 'Completed'] as const

function formatInr(paise: number): string {
  return `₹${(paise / 100).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
}

function formatEta(ms?: number | null): string {
  if (!ms) return 'Calculated upon scheduling'
  const diffS = Math.max(0, Math.round((ms - Date.now()) / 1000))
  const timeStr = new Date(ms).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
  if (diffS <= 0) return `Completing (${timeStr})`
  const mins = Math.floor(diffS / 60)
  const secs = diffS % 60
  return mins > 0 ? `~${mins}m ${secs}s (${timeStr})` : `~${secs}s (${timeStr})`
}

function AvailabilityBadge({ status }: { status: CatalogueProduct['availability_status'] }) {
  if (status === 'AVAILABLE') {
    return (
      <span className="inline-flex items-center gap-1.5 text-[11px] font-mono uppercase tracking-wider px-2.5 py-1 rounded-full bg-emerald-500/10 text-emerald-300 border border-emerald-500/25">
        <span className="w-1.5 h-1.5 rounded-full bg-emerald-400" />
        Available
      </span>
    )
  }
  if (status === 'LIMITED') {
    return (
      <span className="inline-flex items-center gap-1.5 text-[11px] font-mono uppercase tracking-wider px-2.5 py-1 rounded-full bg-orange-500/10 text-orange-300 border border-orange-500/30">
        <span className="w-1.5 h-1.5 rounded-full bg-orange-400" />
        Limited Availability
      </span>
    )
  }
  return (
    <span className="inline-flex items-center gap-1.5 text-[11px] font-mono uppercase tracking-wider px-2.5 py-1 rounded-full bg-red-500/10 text-red-300 border border-red-500/30">
      <span className="w-1.5 h-1.5 rounded-full bg-red-400" />
      Unavailable
    </span>
  )
}

export default function App() {
  const [route, setRoute] = useState<CustomerRoute>('home')
  const [selectedSku, setSelectedSku] = useState<string>('P1')
  const [detailQty, setDetailQty] = useState<number>(5)

  const [currentUser, setCurrentUser] = useState<User | null>(null)
  const [isAuthModalOpen, setIsAuthModalOpen] = useState(false)

  // Authoritative backend catalogue
  const [products, setProducts] = useState<CatalogueProduct[]>([])
  const [catalogueError, setCatalogueError] = useState<string | null>(null)
  const [systemState, setSystemState] = useState<string>('STOPPED')

  // Cart & priority
  const [cart, setCart] = useState<Record<string, number>>({})
  const [orderType, setOrderType] = useState<'standard' | 'rush'>('standard')
  const [availability, setAvailability] = useState<AvailabilityCheckResult | null>(null)
  const [checkingAvail, setCheckingAvail] = useState(false)
  const [checkoutIkey, setCheckoutIkey] = useState<string>(() => `ord-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`)

  // Guest session (server-issued Guest_N + private tracking_token)
  const [guestCreds, setGuestCreds] = useState<GuestCredentials | null>(() => {
    try {
      const raw = sessionStorage.getItem(GUEST_STORAGE_KEY)
      return raw ? JSON.parse(raw) : null
    } catch {
      return null
    }
  })
  const [checkoutMode, setCheckoutMode] = useState<'account' | 'guest'>('guest')
  const [confirmedOrder, setConfirmedOrder] = useState<CustomerOrder | null>(null)

  // Guest manual lookup inputs
  const [lookupGuestId, setLookupGuestId] = useState<string>(guestCreds?.guest_display_id || '')
  const [lookupToken, setLookupToken] = useState<string>(guestCreds?.tracking_token || '')
  const [lookupOrderId, setLookupOrderId] = useState<string>('')

  // Orders, Wallet (secondary prototype feature), Notifications
  const [orders, setOrders] = useState<CustomerOrder[]>([])
  const [walletBalance, setWalletBalance] = useState<number>(0)
  const [notifications, setNotifications] = useState<CustomerNotification[]>([])
  const [notifDrawerOpen, setNotifDrawerOpen] = useState(false)

  const [toast, setToast] = useState<{ msg: string; tone: 'ok' | 'err' } | null>(null)
  const [isSubmitting, setIsSubmitting] = useState(false)
  const [checkoutError, setCheckoutError] = useState<string | null>(null)

  const showToast = useCallback((msg: string, tone: 'ok' | 'err' = 'ok') => {
    setToast({ msg, tone })
    setTimeout(() => setToast(null), 5000)
  }, [])

  // Persist guest credentials in sessionStorage only for the active browser session
  useEffect(() => {
    if (guestCreds) {
      sessionStorage.setItem(GUEST_STORAGE_KEY, JSON.stringify(guestCreds))
      setLookupGuestId(guestCreds.guest_display_id)
      setLookupToken(guestCreds.tracking_token)
    }
  }, [guestCreds])

  // Load authoritative backend catalogue & system status
  const refreshCatalogueAndStatus = useCallback(async () => {
    try {
      const [prods, sys] = await Promise.all([
        apiFetch<CatalogueProduct[]>('/catalogue/products'),
        apiFetch<{ state: string }>('/system/status'),
      ])
      if (Array.isArray(prods)) {
        setProducts(prods)
        setCatalogueError(null)
      }
      if (sys?.state) setSystemState(sys.state)
    } catch (err: any) {
      setCatalogueError(err?.message || 'Unable to connect to AutoPack catalogue service.')
    }
  }, [])

  useEffect(() => {
    refreshCatalogueAndStatus()
    const timer = setInterval(refreshCatalogueAndStatus, 5000)
    return () => clearInterval(timer)
  }, [refreshCatalogueAndStatus])

  // Firebase Auth listener
  useEffect(() => {
    const unsub = onAuthStateChanged(auth, (user) => {
      setCurrentUser(user)
      if (user) {
        setCheckoutMode('account')
      } else {
        setWalletBalance(0)
      }
    })
    return () => unsub()
  }, [])

  // Load orders, notifications, and wallet for active identity (Account or Verified Guest)
  const refreshCustomerRecords = useCallback(async () => {
    if (currentUser) {
      try {
        const [ords, notifs, wallet] = await Promise.all([
          apiFetch<CustomerOrder[]>('/orders').catch(() => []),
          apiFetch<CustomerNotification[]>(`/orders/notifications/${encodeURIComponent(currentUser.uid)}`).catch(() => []),
          apiFetch<{ balance_paise: number }>(`/orders/wallet/${encodeURIComponent(currentUser.uid)}`).catch(() => null),
        ])
        if (Array.isArray(ords)) setOrders(ords)
        if (Array.isArray(notifs)) setNotifications(notifs)
        if (wallet && typeof wallet.balance_paise === 'number') setWalletBalance(wallet.balance_paise)
      } catch {
        // Handled per-call above
      }
      return
    }

    if (guestCreds?.guest_display_id && guestCreds?.tracking_token) {
      const gHeaders = buildGuestHeaders(guestCreds.guest_display_id, guestCreds.tracking_token)
      try {
        const [ords, notifs] = await Promise.all([
          apiFetch<CustomerOrder[]>('/orders', { headers: gHeaders }).catch(() => []),
          apiFetch<CustomerNotification[]>(
            `/orders/notifications/${encodeURIComponent(guestCreds.guest_display_id)}`,
            { headers: gHeaders }
          ).catch(() => []),
        ])
        if (Array.isArray(ords)) setOrders(ords)
        if (Array.isArray(notifs)) setNotifications(notifs)
      } catch {
        // Handled cleanly
      }
    } else {
      setOrders([])
      setNotifications([])
    }
  }, [currentUser, guestCreds])

  useEffect(() => {
    refreshCustomerRecords()
    const timer = setInterval(refreshCustomerRecords, 4000)
    return () => clearInterval(timer)
  }, [refreshCustomerRecords])

  // Authoritative backend cart availability & pricing check
  const activeItems = useMemo(() => {
    const out: Record<string, number> = {}
    for (const [k, v] of Object.entries(cart)) {
      if (v > 0) out[k] = v
    }
    return out
  }, [cart])

  const totalBalls = useMemo(
    () => Object.values(activeItems).reduce((s, n) => s + n, 0),
    [activeItems]
  )

  useEffect(() => {
    if (totalBalls === 0) {
      setAvailability(null)
      return
    }
    let active = true
    setCheckingAvail(true)
    apiFetch<AvailabilityCheckResult>('/catalogue/check-availability', {
      method: 'POST',
      body: JSON.stringify({ items: activeItems, order_type: orderType }),
    })
      .then((res) => {
        if (active) setAvailability(res)
      })
      .catch(() => {
        if (active) setAvailability(null)
      })
      .finally(() => {
        if (active) setCheckingAvail(false)
      })
    return () => {
      active = false
    }
  }, [activeItems, orderType, totalBalls])

  const resetIdempotencyKey = () => {
    setCheckoutIkey(`ord-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`)
  }

  const updateCartQuantity = (sku: string, nextQty: number) => {
    const clamped = Math.max(0, Math.min(20, Math.floor(nextQty || 0)))
    const otherTotal = Object.entries(cart)
      .filter(([id]) => id !== sku)
      .reduce((sum, [, q]) => sum + q, 0)
    if (otherTotal + clamped > 80) {
      showToast('Single-box limit is 80 spheres total across all products.', 'err')
      return
    }
    setCart((prev) => {
      const next = { ...prev }
      if (clamped <= 0) delete next[sku]
      else next[sku] = clamped
      return next
    })
    resetIdempotencyKey()
    setCheckoutError(null)
  }

  const addToCart = (sku: string, qty: number) => {
    const current = cart[sku] || 0
    const next = current + qty
    if (next > 20) {
      showToast('Maximum 20 spheres per product SKU per order.', 'err')
      return
    }
    if (totalBalls + qty > 80) {
      showToast('Maximum 80 spheres total per single-box order.', 'err')
      return
    }
    updateCartQuantity(sku, next)
    showToast(`Added ${qty} × ${sku} to your cart.`)
  }

  const handleOpenProduct = (sku: string) => {
    setSelectedSku(sku)
    setDetailQty(5)
    setRoute('product-detail')
    window.scrollTo({ top: 0, behavior: 'smooth' })
  }

  const handlePlaceOrder = async () => {
    setCheckoutError(null)
    if (totalBalls === 0) {
      setCheckoutError('Your cart is empty.')
      return
    }
    if (systemState !== 'RUNNING') {
      setCheckoutError(`Production intake is currently ${systemState}. Please wait until the facility is RUNNING.`)
      return
    }
    if (availability && !availability.available) {
      setCheckoutError(
        availability.unavailable_products.map((u) => u.reason).join(' ')
      )
      return
    }

    setIsSubmitting(true)
    try {
      let bodyPayload: Record<string, any> = {
        idempotency_key: checkoutIkey,
        items: activeItems,
        order_type: orderType,
        session_id: 'customer-web',
      }

      if (checkoutMode === 'account') {
        if (!currentUser) {
          setIsAuthModalOpen(true)
          setIsSubmitting(false)
          return
        }
        bodyPayload.customer_id = currentUser.uid
      } else {
        let creds = guestCreds
        if (!creds) {
          const issued = await apiFetch<GuestCredentials>('/orders/guest/session', {
            method: 'POST',
          })
          creds = {
            guest_display_id: issued.guest_display_id,
            tracking_token: issued.tracking_token,
          }
          setGuestCreds(creds)
        }
        bodyPayload.guest_display_id = creds.guest_display_id
        bodyPayload.tracking_token = creds.tracking_token
      }

      const created = await apiFetch<CustomerOrder>('/orders', {
        method: 'POST',
        body: JSON.stringify(bodyPayload),
      })

      setConfirmedOrder(created)
      setCart({})
      resetIdempotencyKey()
      await refreshCustomerRecords()
      await refreshCatalogueAndStatus()
      showToast(`Order ${created.order_id} placed successfully.`)
    } catch (err: any) {
      setCheckoutError(err?.message || 'Unable to place order.')
    } finally {
      setIsSubmitting(false)
    }
  }

  const handleGuestLookup = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!lookupGuestId.trim() || !lookupToken.trim()) {
      showToast('Enter both Guest ID (e.g. Guest_1) and private tracking token.', 'err')
      return
    }
    try {
      const gHeaders = buildGuestHeaders(lookupGuestId.trim(), lookupToken.trim())
      if (lookupOrderId.trim()) {
        const single = await apiFetch<CustomerOrder>(
          `/orders/${encodeURIComponent(lookupOrderId.trim())}`,
          { headers: gHeaders }
        )
        setGuestCreds({ guest_display_id: lookupGuestId.trim(), tracking_token: lookupToken.trim() })
        setOrders([single])
        showToast(`Verified order ${single.order_id}.`)
      } else {
        const list = await apiFetch<CustomerOrder[]>('/orders', { headers: gHeaders })
        setGuestCreds({ guest_display_id: lookupGuestId.trim(), tracking_token: lookupToken.trim() })
        setOrders(list)
        showToast(`Loaded ${list.length} order(s) for ${lookupGuestId.trim()}.`)
      }
    } catch (err: any) {
      showToast(err?.message || 'Invalid guest ID or tracking token.', 'err')
    }
  }

  const handleCancelOrder = async (orderId: string) => {
    try {
      const gHeaders = !currentUser && guestCreds
        ? buildGuestHeaders(guestCreds.guest_display_id, guestCreds.tracking_token)
        : undefined
      await apiFetch(`/orders/${encodeURIComponent(orderId)}/cancel`, {
        method: 'POST',
        headers: gHeaders,
      })
      await refreshCustomerRecords()
      showToast(`Order ${orderId} cancelled before production began.`)
    } catch (err: any) {
      showToast(err?.message || 'Cancellation failed.', 'err')
    }
  }

  const handleTopUp = async (amountPaise: number) => {
    if (!currentUser) {
      setIsAuthModalOpen(true)
      return
    }
    try {
      const res = await apiFetch<{ new_balance_paise: number }>(
        `/orders/wallet/${encodeURIComponent(currentUser.uid)}/topup`,
        {
          method: 'POST',
          body: JSON.stringify({
            amount_paise: amountPaise,
            idempotency_key: `topup-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
          }),
        }
      )
      if (typeof res?.new_balance_paise === 'number') {
        setWalletBalance(res.new_balance_paise)
        showToast(`Prototype billing credit added: ${formatInr(amountPaise)}.`)
      }
    } catch (err: any) {
      showToast(err?.message || 'Top-up failed.', 'err')
    }
  }

  const handleMarkNotificationRead = async (notificationId: string) => {
    try {
      const gHeaders = !currentUser && guestCreds
        ? buildGuestHeaders(guestCreds.guest_display_id, guestCreds.tracking_token)
        : undefined
      await apiFetch(`/orders/notifications/${encodeURIComponent(notificationId)}/read`, {
        method: 'POST',
        headers: gHeaders,
      })
      setNotifications((prev) =>
        prev.map((n) => (n.notification_id === notificationId ? { ...n, read: true } : n))
      )
    } catch {
      // Ignore transient mark-read failure
    }
  }

  const unreadNotifs = notifications.filter((n) => !n.read).length
  const selectedProduct = products.find((p) => p.id === selectedSku) || products[0]

  return (
    <div className="min-h-screen bg-[#050507] text-[#f5f5f7] warm-glow-bg flex flex-col">
      <AuthModal
        isOpen={isAuthModalOpen}
        onClose={() => setIsAuthModalOpen(false)}
        currentUser={currentUser}
        onAuthSuccess={(user) => {
          setCurrentUser(user)
          setCheckoutMode('account')
          refreshCustomerRecords()
          showToast(`Signed in as ${user.email}`)
        }}
      />

      {/* Sticky Editorial Navigation */}
      <header className="sticky top-0 z-40 bg-[#050507]/85 backdrop-blur-xl border-b border-white/10">
        <div className="max-w-7xl mx-auto px-6 h-18 py-4 flex items-center justify-between gap-6">
          <button
            onClick={() => setRoute('home')}
            className="flex items-center gap-3 text-left group"
          >
            <span className="w-2.5 h-2.5 rounded-full bg-orange-500 shadow-[0_0_12px_rgba(249,115,22,0.8)] group-hover:scale-110 transition" />
            <span className="font-display text-lg font-bold tracking-[0.14em] uppercase text-white">
              AUTOPACK
            </span>
          </button>

          <nav className="hidden md:flex items-center gap-8 text-sm">
            {(
              [
                { id: 'home', label: 'Home' },
                { id: 'products', label: 'Products' },
                { id: 'cart', label: `Cart${totalBalls > 0 ? ` (${totalBalls})` : ''}` },
                { id: 'orders', label: 'Orders' },
                { id: 'account', label: 'Account' },
              ] as const
            ).map((item) => {
              const active =
                route === item.id || (item.id === 'products' && route === 'product-detail') || (item.id === 'cart' && route === 'checkout')
              return (
                <button
                  key={item.id}
                  onClick={() => setRoute(item.id)}
                  className={`relative py-1 transition font-medium ${
                    active ? 'text-white' : 'text-zinc-400 hover:text-zinc-100'
                  }`}
                >
                  {item.label}
                  {active && (
                    <span className="absolute inset-x-0 -bottom-1 h-0.5 bg-orange-500 rounded-full" />
                  )}
                </button>
              )
            })}
          </nav>

          <div className="flex items-center gap-3">
            {/* Production Intake Pill */}
            <div className="hidden sm:flex items-center gap-2 px-3 py-1.5 rounded-full bg-white/[0.03] border border-white/10 text-[11px] font-mono">
              <span
                className={`w-1.5 h-1.5 rounded-full ${
                  systemState === 'RUNNING'
                    ? 'bg-emerald-400 animate-pulse'
                    : systemState === 'PAUSED'
                    ? 'bg-orange-400'
                    : 'bg-zinc-500'
                }`}
              />
              <span className="text-zinc-300">
                {systemState === 'RUNNING' ? 'Accepting Orders' : `Plant ${systemState}`}
              </span>
            </div>

            {/* Website-Only Notifications */}
            <button
              onClick={() => setNotifDrawerOpen((v) => !v)}
              aria-label="Notifications"
              className="relative px-3 py-1.5 rounded-full bg-white/[0.04] hover:bg-white/[0.08] border border-white/10 text-xs font-medium text-zinc-200 transition"
            >
              Alerts
              {unreadNotifs > 0 && (
                <span className="ml-1.5 px-1.5 py-0.5 rounded-full bg-orange-500 text-black font-bold text-[10px]">
                  {unreadNotifs}
                </span>
              )}
            </button>

            <button
              onClick={() => setIsAuthModalOpen(true)}
              className="px-4 py-1.5 rounded-full bg-white text-black hover:bg-orange-400 hover:text-black text-xs font-semibold transition"
            >
              {currentUser ? currentUser.email?.split('@')[0] : guestCreds ? guestCreds.guest_display_id : 'Sign In'}
            </button>
          </div>
        </div>

        {/* Mobile Nav */}
        <div className="md:hidden flex justify-around border-t border-white/5 px-4 py-2 text-xs">
          {(['home', 'products', 'cart', 'orders', 'account'] as const).map((tab) => (
            <button
              key={tab}
              onClick={() => setRoute(tab)}
              className={`capitalize py-1 ${route === tab ? 'text-orange-400 font-semibold' : 'text-zinc-400'}`}
            >
              {tab}
              {tab === 'cart' && totalBalls > 0 ? ` (${totalBalls})` : ''}
            </button>
          ))}
        </div>
      </header>

      {/* Website Notifications Slide-Over */}
      {notifDrawerOpen && (
        <div className="fixed inset-0 z-50 flex justify-end bg-black/60 backdrop-blur-sm">
          <div className="w-full max-w-md bg-[#0b0b0f] border-l border-white/10 h-full p-6 flex flex-col">
            <div className="flex items-center justify-between pb-4 border-b border-white/10">
              <div>
                <div className="text-[11px] font-mono uppercase tracking-[0.2em] text-orange-400">In-Website Updates</div>
                <h3 className="text-lg font-bold text-white">Order Notifications</h3>
              </div>
              <button
                onClick={() => setNotifDrawerOpen(false)}
                className="w-8 h-8 rounded-full border border-white/10 text-zinc-400 hover:text-white"
              >
                ✕
              </button>
            </div>
            <div className="flex-1 overflow-y-auto py-4 space-y-3">
              {notifications.length === 0 ? (
                <div className="text-sm text-zinc-500 text-center py-16">
                  {currentUser || guestCreds
                    ? 'No order notifications yet. Updates appear automatically as your order progresses.'
                    : 'Sign in or place a guest order to receive live status updates here.'}
                </div>
              ) : (
                notifications.map((n) => (
                  <div
                    key={n.notification_id}
                    onClick={() => !n.read && handleMarkNotificationRead(n.notification_id)}
                    className={`p-4 rounded-2xl border transition cursor-pointer ${
                      n.read
                        ? 'bg-[#050507] border-white/5 text-zinc-400'
                        : 'bg-orange-500/[0.06] border-orange-500/30 text-zinc-100'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2 mb-1">
                      <span className="text-xs font-semibold text-white">{n.title}</span>
                      <span className="text-[10px] font-mono text-zinc-500">
                        {n.created_at ? new Date(n.created_at).toLocaleTimeString() : ''}
                      </span>
                    </div>
                    <p className="text-xs leading-relaxed text-zinc-300">{n.message}</p>
                  </div>
                ))
              )}
            </div>
          </div>
        </div>
      )}

      {/* Toast */}
      {toast && (
        <div
          className={`fixed bottom-6 right-6 z-50 px-5 py-3.5 rounded-2xl border backdrop-blur-xl shadow-2xl text-xs font-medium flex items-center gap-3 ${
            toast.tone === 'err'
              ? 'bg-red-950/90 border-red-500/50 text-red-100'
              : 'bg-[#121218]/95 border-orange-500/40 text-white'
          }`}
        >
          <span className={`w-2 h-2 rounded-full ${toast.tone === 'err' ? 'bg-red-400' : 'bg-orange-400'}`} />
          <span>{toast.msg}</span>
        </div>
      )}

      {/* Global Catalogue Error Banner */}
      {catalogueError && (
        <div className="max-w-7xl mx-auto w-full px-6 pt-6">
          <div className="bg-red-950/40 border border-red-500/30 rounded-2xl px-5 py-3 text-xs text-red-200 flex justify-between items-center">
            <span>{catalogueError}</span>
            <button onClick={refreshCatalogueAndStatus} className="underline text-orange-300 font-semibold">
              Retry
            </button>
          </div>
        </div>
      )}

      {/* Main Views */}
      <main className="flex-1 w-full">
        {/* HOME PAGE */}
        {route === 'home' && (
          <div className="space-y-24 pb-24">
            {/* Hero */}
            <section className="max-w-7xl mx-auto px-6 pt-16 lg:pt-24 grid grid-cols-1 lg:grid-cols-12 gap-12 items-center">
              <div className="lg:col-span-6 space-y-8">
                <div className="inline-flex items-center gap-2.5 px-3.5 py-1.5 rounded-full bg-white/[0.04] border border-white/10 text-[11px] font-mono uppercase tracking-[0.2em] text-orange-400">
                  <span className="w-1.5 h-1.5 rounded-full bg-orange-500" />
                  Optical Borosilicate Manufacturing
                </div>
                <h1 className="font-display text-5xl sm:text-6xl lg:text-7xl font-bold tracking-tight text-white leading-[1.03]">
                  Precision Glass Spheres,{' '}
                  <span className="text-transparent bg-clip-text bg-gradient-to-r from-orange-400 via-amber-300 to-orange-500">
                    Packed on Demand.
                  </span>
                </h1>
                <p className="text-base sm:text-lg text-zinc-400 max-w-xl leading-relaxed font-light">
                  AutoPack crafts 3.0 mm optical-grade transparent glass spheres across four signature hues—orchestrated by an observation-based Digital Twin for verified quality and exact delivery windows.
                </p>
                <div className="flex flex-wrap items-center gap-4 pt-2">
                  <button
                    onClick={() => setRoute('products')}
                    className="px-7 py-3.5 rounded-full bg-orange-500 hover:bg-orange-400 text-black font-semibold text-sm transition shadow-[0_0_32px_rgba(249,115,22,0.35)]"
                  >
                    Explore Spheres
                  </button>
                  <button
                    onClick={() => setRoute('orders')}
                    className="px-7 py-3.5 rounded-full bg-white/[0.04] hover:bg-white/[0.08] border border-white/15 text-white font-medium text-sm transition"
                  >
                    Track an Order
                  </button>
                </div>
              </div>

              <div className="lg:col-span-6">
                <div className="relative rounded-3xl overflow-hidden border border-white/10 bg-[#0b0b0f] shadow-[0_30px_90px_rgba(0,0,0,0.9)]">
                  <img
                    src="/images/hero-precision.png"
                    alt="AutoPack Precision Glass Spheres"
                    className="w-full h-[360px] sm:h-[440px] object-cover opacity-95"
                  />
                  <div className="absolute inset-0 bg-gradient-to-t from-[#050507] via-transparent to-transparent" />
                  <div className="absolute bottom-6 left-6 right-6 flex justify-between items-end">
                    <div>
                      <div className="text-[11px] font-mono uppercase tracking-[0.18em] text-orange-400">
                        Single-Box Custom Assortment
                      </div>
                      <div className="text-sm text-zinc-200 mt-0.5">
                        Mix up to 80 calibrated spheres per dispatch
                      </div>
                    </div>
                    <span className="text-xs font-mono text-zinc-400">3.00 mm ±0.01</span>
                  </div>
                </div>
              </div>
            </section>

            {/* Manufacturing Capabilities */}
            <section className="max-w-7xl mx-auto px-6">
              <div className="border-t border-white/10 pt-16 grid grid-cols-1 md:grid-cols-3 gap-10">
                <div className="space-y-3">
                  <span className="text-[11px] font-mono uppercase tracking-[0.2em] text-orange-400">01 · Calibration</span>
                  <h3 className="text-xl font-semibold text-white">Optical Grade Tolerance</h3>
                  <p className="text-sm text-zinc-400 leading-relaxed">
                    Every ruby, amber, cobalt, and emerald sphere is precision-ground to 3.0 mm nominal diameter with optical mirror polish.
                  </p>
                </div>
                <div className="space-y-3">
                  <span className="text-[11px] font-mono uppercase tracking-[0.2em] text-orange-400">02 · Orchestration</span>
                  <h3 className="text-xl font-semibold text-white">Autonomous Batch Scheduling</h3>
                  <p className="text-sm text-zinc-400 leading-relaxed">
                    Orders collected in 60-second production windows are evaluated through our Digital Twin to provide dependable completion windows.
                  </p>
                </div>
                <div className="space-y-3">
                  <span className="text-[11px] font-mono uppercase tracking-[0.2em] text-orange-400">03 · Containment</span>
                  <h3 className="text-xl font-semibold text-white">Single-Box Integrity</h3>
                  <p className="text-sm text-zinc-400 leading-relaxed">
                    Order up to 20 spheres per colour and 80 total in a single verified pack, with transparent milestone tracking from placement to delivery.
                  </p>
                </div>
              </div>
            </section>

            {/* Product Discovery Showcase (NO prices on Home cards) */}
            <section className="max-w-7xl mx-auto px-6 space-y-10">
              <div className="flex flex-wrap justify-between items-end gap-4">
                <div>
                  <span className="text-[11px] font-mono uppercase tracking-[0.2em] text-orange-400">The Collection</span>
                  <h2 className="text-3xl sm:text-4xl font-bold text-white mt-2">Four Signature Glass Editions</h2>
                </div>
                <button
                  onClick={() => setRoute('products')}
                  className="text-sm text-orange-400 hover:text-orange-300 font-medium transition"
                >
                  View Full Catalogue →
                </button>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-6">
                {products.map((p) => (
                  <button
                    key={p.id}
                    onClick={() => handleOpenProduct(p.id)}
                    className="group text-left bg-[#0b0b0f] hover:bg-[#111117] border border-white/10 hover:border-orange-500/40 rounded-3xl p-5 transition flex flex-col justify-between"
                  >
                    <div className="aspect-square rounded-2xl bg-[#050507] overflow-hidden mb-5 border border-white/5 flex items-center justify-center">
                      <img
                        src={p.image_url}
                        alt={p.title}
                        className="w-full h-full object-cover group-hover:scale-105 transition duration-500"
                      />
                    </div>
                    <div className="space-y-2">
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-xs font-mono text-zinc-500">{p.id}</span>
                        <AvailabilityBadge status={p.availability_status} />
                      </div>
                      <h3 className="text-lg font-semibold text-white group-hover:text-orange-300 transition">
                        {p.title}
                      </h3>
                      <p className="text-xs text-zinc-400 line-clamp-2 leading-relaxed">{p.subtitle}</p>
                    </div>
                  </button>
                ))}
              </div>
            </section>
          </div>
        )}

        {/* PRODUCTS GALLERY (NO prices on gallery cards) */}
        {route === 'products' && (
          <section className="max-w-7xl mx-auto px-6 py-16 space-y-12">
            <div className="max-w-2xl space-y-3">
              <span className="text-[11px] font-mono uppercase tracking-[0.2em] text-orange-400">Catalogue</span>
              <h1 className="text-4xl sm:text-5xl font-bold text-white">Precision Glass Spheres</h1>
              <p className="text-sm text-zinc-400 leading-relaxed">
                Select any sphere to view full optical specifications, pricing, and configure quantities (up to 20 per colour, 80 spheres per pack).
              </p>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-2 gap-8">
              {products.map((p) => (
                <div
                  key={p.id}
                  onClick={() => handleOpenProduct(p.id)}
                  className="group cursor-pointer bg-[#0b0b0f] hover:bg-[#111117] border border-white/10 hover:border-orange-500/40 rounded-3xl p-6 sm:p-8 grid grid-cols-1 sm:grid-cols-12 gap-6 items-center transition"
                >
                  <div className="sm:col-span-5 aspect-square rounded-2xl bg-[#050507] overflow-hidden border border-white/5">
                    <img
                      src={p.image_url}
                      alt={p.title}
                      className="w-full h-full object-cover group-hover:scale-105 transition duration-500"
                    />
                  </div>
                  <div className="sm:col-span-7 space-y-4">
                    <div className="flex items-center justify-between">
                      <span className="text-xs font-mono uppercase tracking-widest text-zinc-500">{p.id} · {p.colour}</span>
                      <AvailabilityBadge status={p.availability_status} />
                    </div>
                    <div>
                      <h2 className="text-2xl font-bold text-white group-hover:text-orange-300 transition">{p.title}</h2>
                      <p className="text-xs text-zinc-400 mt-1">{p.subtitle}</p>
                    </div>
                    <p className="text-xs text-zinc-400 leading-relaxed">{p.description}</p>
                    <div className="pt-2 flex items-center justify-between text-xs font-mono text-zinc-500 border-t border-white/10">
                      <span>{p.specs.diameter_mm} mm · {p.specs.tolerance_mm}</span>
                      <span className="text-orange-400 font-semibold group-hover:translate-x-1 transition">
                        Configure &amp; Price →
                      </span>
                    </div>
                  </div>
                </div>
              ))}
            </div>
          </section>
        )}

        {/* PRODUCT DETAIL PAGE (Prices & Quantity Selector) */}
        {route === 'product-detail' && selectedProduct && (
          <section className="max-w-7xl mx-auto px-6 py-12 lg:py-20 space-y-10">
            <button
              onClick={() => setRoute('products')}
              className="text-xs font-mono uppercase tracking-wider text-zinc-400 hover:text-orange-400 transition"
            >
              ← Back to Products
            </button>

            <div className="grid grid-cols-1 lg:grid-cols-12 gap-12 items-start">
              <div className="lg:col-span-6 bg-[#0b0b0f] border border-white/10 rounded-3xl p-6 sm:p-10">
                <div className="aspect-square rounded-2xl bg-[#050507] overflow-hidden border border-white/5">
                  <img
                    src={selectedProduct.image_url}
                    alt={selectedProduct.title}
                    className="w-full h-full object-cover"
                  />
                </div>
              </div>

              <div className="lg:col-span-6 space-y-8">
                <div className="space-y-3">
                  <div className="flex items-center gap-3">
                    <span className="text-xs font-mono uppercase tracking-[0.2em] text-orange-400">
                      SKU {selectedProduct.id}
                    </span>
                    <AvailabilityBadge status={selectedProduct.availability_status} />
                  </div>
                  <h1 className="text-4xl sm:text-5xl font-bold text-white">{selectedProduct.title}</h1>
                  <p className="text-sm text-zinc-400">{selectedProduct.subtitle}</p>
                </div>

                <div className="flex items-baseline gap-3 pb-6 border-b border-white/10">
                  <span className="text-3xl font-mono font-bold text-white">
                    {formatInr(selectedProduct.price_paise)}
                  </span>
                  <span className="text-xs font-mono text-zinc-500">per calibrated sphere</span>
                </div>

                <p className="text-sm text-zinc-300 leading-relaxed">{selectedProduct.description}</p>

                {/* Technical Specifications */}
                <div className="grid grid-cols-2 gap-4 bg-[#0b0b0f] border border-white/10 rounded-2xl p-5 text-xs">
                  <div>
                    <div className="text-zinc-500 font-mono uppercase text-[10px]">Material</div>
                    <div className="text-zinc-100 mt-1">{selectedProduct.specs.material}</div>
                  </div>
                  <div>
                    <div className="text-zinc-500 font-mono uppercase text-[10px]">Diameter &amp; Tolerance</div>
                    <div className="text-zinc-100 mt-1 font-mono">
                      {selectedProduct.specs.diameter_mm} mm ({selectedProduct.specs.tolerance_mm})
                    </div>
                  </div>
                  <div>
                    <div className="text-zinc-500 font-mono uppercase text-[10px]">Surface Finish</div>
                    <div className="text-zinc-100 mt-1">{selectedProduct.specs.finish}</div>
                  </div>
                  <div>
                    <div className="text-zinc-500 font-mono uppercase text-[10px]">Refractive Index</div>
                    <div className="text-zinc-100 mt-1 font-mono">{selectedProduct.specs.refractive_index}</div>
                  </div>
                </div>

                {/* Quantity Selector */}
                <div className="space-y-4">
                  <div className="flex items-center justify-between text-xs">
                    <span className="font-mono uppercase tracking-wider text-zinc-400">Select Quantity</span>
                    <span className="text-zinc-500 font-mono">Max 20 per product · 80 total pack</span>
                  </div>
                  <div className="flex flex-wrap items-center gap-4">
                    <div className="flex items-center bg-[#0b0b0f] border border-white/15 rounded-full p-1">
                      <button
                        onClick={() => setDetailQty((q) => Math.max(1, q - 1))}
                        className="w-10 h-10 rounded-full hover:bg-white/10 text-lg text-white transition"
                      >
                        −
                      </button>
                      <input
                        type="number"
                        min={1}
                        max={20}
                        value={detailQty}
                        onChange={(e) => setDetailQty(Math.max(1, Math.min(20, Number(e.target.value) || 1)))}
                        className="w-16 bg-transparent text-center font-mono font-bold text-white focus:outline-none"
                      />
                      <button
                        onClick={() => setDetailQty((q) => Math.min(20, q + 1))}
                        className="w-10 h-10 rounded-full hover:bg-white/10 text-lg text-white transition"
                      >
                        +
                      </button>
                    </div>

                    <button
                      onClick={() => addToCart(selectedProduct.id, detailQty)}
                      disabled={!selectedProduct.is_available}
                      className="flex-1 min-w-[200px] py-3.5 px-7 rounded-full bg-orange-500 hover:bg-orange-400 disabled:bg-zinc-800 disabled:text-zinc-500 text-black font-semibold text-sm transition shadow-lg shadow-orange-500/20"
                    >
                      {selectedProduct.is_available
                        ? `Add to Cart · ${formatInr(selectedProduct.price_paise * detailQty)}`
                        : 'Currently Unavailable'}
                    </button>
                  </div>
                </div>
              </div>
            </div>
          </section>
        )}

        {/* CART PAGE */}
        {route === 'cart' && (
          <section className="max-w-5xl mx-auto px-6 py-16 space-y-10">
            <div className="flex flex-wrap justify-between items-end gap-4">
              <div>
                <span className="text-[11px] font-mono uppercase tracking-[0.2em] text-orange-400">Your Assortment</span>
                <h1 className="text-4xl font-bold text-white mt-1">Shopping Cart</h1>
              </div>
              <span className="text-xs font-mono text-zinc-400">
                {totalBalls} / 80 spheres in single pack
              </span>
            </div>

            {totalBalls === 0 ? (
              <div className="bg-[#0b0b0f] border border-white/10 rounded-3xl p-16 text-center space-y-5">
                <p className="text-zinc-400 text-sm">Your cart is empty.</p>
                <button
                  onClick={() => setRoute('products')}
                  className="px-6 py-3 rounded-full bg-orange-500 hover:bg-orange-400 text-black font-semibold text-sm transition"
                >
                  Browse Spheres
                </button>
              </div>
            ) : (
              <div className="grid grid-cols-1 lg:grid-cols-12 gap-8 items-start">
                <div className="lg:col-span-7 space-y-4">
                  {Object.entries(activeItems).map(([sku, qty]) => {
                    const p = products.find((pr) => pr.id === sku)
                    return (
                      <div
                        key={sku}
                        className="bg-[#0b0b0f] border border-white/10 rounded-2xl p-5 flex items-center justify-between gap-4"
                      >
                        <div className="flex items-center gap-4">
                          {p && (
                            <img
                              src={p.image_url}
                              alt={p.title}
                              className="w-16 h-16 rounded-xl object-cover bg-[#050507] border border-white/10"
                            />
                          )}
                          <div>
                            <div className="text-sm font-semibold text-white">{p?.title || sku}</div>
                            <div className="text-xs font-mono text-zinc-400 mt-0.5">
                              {p ? `${formatInr(p.price_paise)} each` : sku}
                            </div>
                          </div>
                        </div>

                        <div className="flex items-center gap-4">
                          <div className="flex items-center bg-[#050507] border border-white/10 rounded-full px-1 py-0.5">
                            <button
                              onClick={() => updateCartQuantity(sku, qty - 1)}
                              className="w-7 h-7 rounded-full hover:bg-white/10 text-sm"
                            >
                              −
                            </button>
                            <span className="w-8 text-center font-mono text-xs font-bold">{qty}</span>
                            <button
                              onClick={() => updateCartQuantity(sku, qty + 1)}
                              className="w-7 h-7 rounded-full hover:bg-white/10 text-sm"
                            >
                              +
                            </button>
                          </div>
                          <div className="text-right min-w-[90px]">
                            <div className="font-mono text-sm font-semibold text-white">
                              {p ? formatInr(p.price_paise * qty) : '—'}
                            </div>
                            <button
                              onClick={() => updateCartQuantity(sku, 0)}
                              className="text-[11px] text-zinc-500 hover:text-red-400 transition"
                            >
                              Remove
                            </button>
                          </div>
                        </div>
                      </div>
                    )
                  })}

                  {/* Priority Selection */}
                  <div className="bg-[#0b0b0f] border border-white/10 rounded-2xl p-5 space-y-3">
                    <div className="text-xs font-mono uppercase tracking-wider text-zinc-400">Production Priority</div>
                    <div className="grid grid-cols-2 gap-3">
                      <button
                        onClick={() => { setOrderType('standard'); resetIdempotencyKey() }}
                        className={`p-4 rounded-xl border text-left transition ${
                          orderType === 'standard'
                            ? 'border-orange-500 bg-orange-500/10 text-white'
                            : 'border-white/10 text-zinc-400 hover:border-white/25'
                        }`}
                      >
                        <div className="font-semibold text-sm">Standard</div>
                        <div className="text-xs text-zinc-400 mt-1">Standard batch scheduling · No fee</div>
                      </button>
                      <button
                        onClick={() => { setOrderType('rush'); resetIdempotencyKey() }}
                        className={`p-4 rounded-xl border text-left transition ${
                          orderType === 'rush'
                            ? 'border-orange-500 bg-orange-500/10 text-white'
                            : 'border-white/10 text-zinc-400 hover:border-white/25'
                        }`}
                      >
                        <div className="font-semibold text-sm flex items-center justify-between">
                          <span>Rush Priority</span>
                          <span className="text-[11px] font-mono text-orange-400">+20%</span>
                        </div>
                        <div className="text-xs text-zinc-400 mt-1">Expedited deadline weighting</div>
                      </button>
                    </div>
                  </div>
                </div>

                {/* Price Breakdown & Availability */}
                <div className="lg:col-span-5 bg-[#0b0b0f] border border-white/10 rounded-3xl p-6 space-y-5">
                  <h2 className="text-lg font-semibold text-white">Order Summary</h2>

                  {availability && !availability.available && (
                    <div className="bg-red-950/50 border border-red-500/40 rounded-2xl p-4 space-y-1.5 text-xs text-red-200">
                      <div className="font-semibold text-red-300">Unavailable Quantities Detected</div>
                      {availability.unavailable_products.map((u) => (
                        <div key={u.sku}>• {u.reason}</div>
                      ))}
                    </div>
                  )}

                  <div className="space-y-2.5 text-sm border-t border-white/10 pt-4">
                    <div className="flex justify-between text-zinc-400">
                      <span>Subtotal ({totalBalls} spheres)</span>
                      <span className="font-mono text-zinc-200">
                        {availability ? formatInr(availability.subtotal_paise) : 'Calculating…'}
                      </span>
                    </div>
                    {orderType === 'rush' && (
                      <div className="flex justify-between text-orange-400">
                        <span>Rush Surcharge (20%)</span>
                        <span className="font-mono">
                          +{availability ? formatInr(availability.rush_surcharge_paise) : '…'}
                        </span>
                      </div>
                    )}
                    <div className="flex justify-between text-zinc-400 text-xs pt-1">
                      <span>Estimated Completion</span>
                      <span className="font-mono text-zinc-200">
                        {availability ? `~${availability.estimated_completion_seconds}s` : '—'}
                      </span>
                    </div>
                    <div className="flex justify-between text-lg font-bold text-white pt-3 border-t border-white/10">
                      <span>Total</span>
                      <span className="font-mono text-orange-400">
                        {availability ? formatInr(availability.total_paise) : '—'}
                      </span>
                    </div>
                  </div>

                  <button
                    onClick={() => { setConfirmedOrder(null); setCheckoutError(null); setRoute('checkout') }}
                    disabled={checkingAvail || (availability !== null && !availability.available)}
                    className="w-full py-3.5 rounded-full bg-orange-500 hover:bg-orange-400 disabled:bg-zinc-800 disabled:text-zinc-500 text-black font-semibold text-sm transition"
                  >
                    {checkingAvail ? 'Verifying Availability…' : 'Proceed to Checkout'}
                  </button>
                </div>
              </div>
            )}
          </section>
        )}

        {/* CHECKOUT PAGE */}
        {route === 'checkout' && (
          <section className="max-w-4xl mx-auto px-6 py-16 space-y-8">
            {confirmedOrder ? (
              <div className="bg-[#0b0b0f] border border-orange-500/30 rounded-3xl p-8 sm:p-10 space-y-6">
                <div className="flex flex-wrap items-center justify-between gap-4">
                  <div>
                    <span className="text-[11px] font-mono uppercase tracking-[0.2em] text-emerald-400">
                      Order Confirmed
                    </span>
                    <h1 className="text-3xl font-bold text-white mt-1">{confirmedOrder.order_id}</h1>
                  </div>
                  <span className="px-3.5 py-1.5 rounded-full bg-orange-500/15 border border-orange-500/30 text-orange-300 text-xs font-mono font-semibold">
                    {confirmedOrder.customer_status}
                  </span>
                </div>

                {guestCreds && !currentUser && (
                  <div className="bg-[#050507] border border-orange-500/40 rounded-2xl p-5 space-y-2">
                    <div className="text-xs font-semibold text-orange-300">
                      Save Your Guest Tracking Credentials
                    </div>
                    <p className="text-xs text-zinc-400">
                      Use your display ID together with your private tracking token to check progress or cancel before production begins.
                    </p>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-2 font-mono text-xs">
                      <div className="bg-white/[0.03] border border-white/10 rounded-xl p-3">
                        <div className="text-[10px] text-zinc-500 uppercase">Guest ID</div>
                        <div className="text-white font-bold mt-0.5">{guestCreds.guest_display_id}</div>
                      </div>
                      <div className="bg-white/[0.03] border border-white/10 rounded-xl p-3">
                        <div className="text-[10px] text-zinc-500 uppercase">Private Tracking Token</div>
                        <div className="text-orange-300 font-bold mt-0.5 break-all">{guestCreds.tracking_token}</div>
                      </div>
                    </div>
                  </div>
                )}

                <div className="grid grid-cols-2 sm:grid-cols-4 gap-4 bg-[#050507] border border-white/10 rounded-2xl p-5 text-xs">
                  <div>
                    <div className="text-zinc-500 font-mono uppercase text-[10px]">Invoice Ref</div>
                    <div className="text-white font-mono mt-1">{confirmedOrder.invoice_ref || `INV-${confirmedOrder.order_id}`}</div>
                  </div>
                  <div>
                    <div className="text-zinc-500 font-mono uppercase text-[10px]">Priority</div>
                    <div className="text-white uppercase font-mono mt-1">{confirmedOrder.order_type}</div>
                  </div>
                  <div>
                    <div className="text-zinc-500 font-mono uppercase text-[10px]">Estimated Completion</div>
                    <div className="text-zinc-200 font-mono mt-1">{formatEta(confirmedOrder.estimated_completion_at_ms)}</div>
                  </div>
                  <div>
                    <div className="text-zinc-500 font-mono uppercase text-[10px]">Total Charged</div>
                    <div className="text-orange-400 font-mono font-bold mt-1">{formatInr(confirmedOrder.total_paise)}</div>
                  </div>
                </div>

                <div className="flex flex-wrap gap-3">
                  <button
                    onClick={() => setRoute('orders')}
                    className="px-6 py-3 rounded-full bg-orange-500 hover:bg-orange-400 text-black font-semibold text-sm transition"
                  >
                    Track Order Status
                  </button>
                  <button
                    onClick={() => { setConfirmedOrder(null); setRoute('products') }}
                    className="px-6 py-3 rounded-full bg-white/[0.05] hover:bg-white/[0.1] border border-white/10 text-white text-sm transition"
                  >
                    Continue Shopping
                  </button>
                </div>
              </div>
            ) : (
              <div className="space-y-8">
                <div>
                  <button onClick={() => setRoute('cart')} className="text-xs font-mono text-zinc-400 hover:text-orange-400">
                    ← Back to Cart
                  </button>
                  <h1 className="text-4xl font-bold text-white mt-2">Checkout</h1>
                </div>

                {systemState !== 'RUNNING' && (
                  <div className="bg-orange-950/30 border border-orange-500/40 rounded-2xl p-4 text-xs text-orange-200">
                    Production facility is currently <strong>{systemState}</strong>. Order placement activates once the facility starts running.
                  </div>
                )}

                {checkoutError && (
                  <div className="bg-red-950/50 border border-red-500/40 rounded-2xl p-4 text-xs text-red-200">
                    {checkoutError}
                  </div>
                )}

                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                  <button
                    onClick={() => setCheckoutMode('guest')}
                    className={`p-5 rounded-2xl border text-left transition ${
                      checkoutMode === 'guest'
                        ? 'border-orange-500 bg-orange-500/10'
                        : 'border-white/10 bg-[#0b0b0f] hover:border-white/25'
                    }`}
                  >
                    <div className="font-semibold text-white">Guest Checkout</div>
                    <div className="text-xs text-zinc-400 mt-1">
                      Receive an atomic Guest ID &amp; private tracking token instantly with no registration required.
                    </div>
                  </button>
                  <button
                    onClick={() => setCheckoutMode('account')}
                    className={`p-5 rounded-2xl border text-left transition ${
                      checkoutMode === 'account'
                        ? 'border-orange-500 bg-orange-500/10'
                        : 'border-white/10 bg-[#0b0b0f] hover:border-white/25'
                    }`}
                  >
                    <div className="font-semibold text-white">Customer Account</div>
                    <div className="text-xs text-zinc-400 mt-1">
                      {currentUser
                        ? `Signed in as ${currentUser.email} (Balance: ${formatInr(walletBalance)})`
                        : 'Sign in or register to bill your prototype account balance.'}
                    </div>
                  </button>
                </div>

                <div className="bg-[#0b0b0f] border border-white/10 rounded-3xl p-6 space-y-4">
                  <div className="flex justify-between text-sm">
                    <span className="text-zinc-400">Assortment ({totalBalls} spheres, {orderType})</span>
                    <span className="font-mono font-bold text-white">
                      {availability ? formatInr(availability.total_paise) : '—'}
                    </span>
                  </div>
                  <div className="flex justify-between text-xs text-zinc-500 font-mono">
                    <span>Idempotency Protection</span>
                    <span>{checkoutIkey}</span>
                  </div>

                  {checkoutMode === 'account' && !currentUser ? (
                    <button
                      onClick={() => setIsAuthModalOpen(true)}
                      className="w-full py-3.5 rounded-full bg-white text-black font-semibold text-sm hover:bg-orange-400 transition"
                    >
                      Sign In / Register to Complete
                    </button>
                  ) : (
                    <button
                      onClick={handlePlaceOrder}
                      disabled={isSubmitting || systemState !== 'RUNNING' || totalBalls === 0 || (availability !== null && !availability.available)}
                      className="w-full py-3.5 rounded-full bg-orange-500 hover:bg-orange-400 disabled:bg-zinc-800 disabled:text-zinc-500 text-black font-semibold text-sm transition"
                    >
                      {isSubmitting
                        ? 'Confirming Order…'
                        : `Confirm Order · ${availability ? formatInr(availability.total_paise) : ''}`}
                    </button>
                  )}
                </div>
              </div>
            )}
          </section>
        )}

        {/* ORDERS & GUEST TRACKING PAGE */}
        {route === 'orders' && (
          <section className="max-w-5xl mx-auto px-6 py-16 space-y-10">
            <div className="flex flex-wrap justify-between items-end gap-4">
              <div>
                <span className="text-[11px] font-mono uppercase tracking-[0.2em] text-orange-400">Live Fulfillment</span>
                <h1 className="text-4xl font-bold text-white mt-1">Orders &amp; Tracking</h1>
              </div>
              <button
                onClick={refreshCustomerRecords}
                className="px-4 py-2 rounded-full bg-white/[0.04] hover:bg-white/[0.08] border border-white/10 text-xs font-mono text-zinc-300"
              >
                Refresh Status
              </button>
            </div>

            {/* Guest Lookup Form */}
            {!currentUser && (
              <form
                onSubmit={handleGuestLookup}
                className="bg-[#0b0b0f] border border-white/10 rounded-3xl p-6 space-y-4"
              >
                <div className="flex flex-wrap justify-between items-center gap-2">
                  <div>
                    <h2 className="text-sm font-semibold text-white">Guest Order Tracking</h2>
                    <p className="text-xs text-zinc-400">
                      Enter your Guest ID and private tracking token to inspect or manage guest orders.
                    </p>
                  </div>
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                  <input
                    type="text"
                    placeholder="Guest ID (e.g. Guest_1)"
                    value={lookupGuestId}
                    onChange={(e) => setLookupGuestId(e.target.value)}
                    className="bg-[#050507] border border-white/15 rounded-xl px-3.5 py-2.5 text-xs font-mono text-white placeholder-zinc-600 focus:outline-none focus:border-orange-500"
                  />
                  <input
                    type="text"
                    placeholder="Private Tracking Token"
                    value={lookupToken}
                    onChange={(e) => setLookupToken(e.target.value)}
                    className="bg-[#050507] border border-white/15 rounded-xl px-3.5 py-2.5 text-xs font-mono text-white placeholder-zinc-600 focus:outline-none focus:border-orange-500"
                  />
                  <div className="flex gap-2">
                    <input
                      type="text"
                      placeholder="Order ID (optional)"
                      value={lookupOrderId}
                      onChange={(e) => setLookupOrderId(e.target.value)}
                      className="flex-1 bg-[#050507] border border-white/15 rounded-xl px-3.5 py-2.5 text-xs font-mono text-white placeholder-zinc-600 focus:outline-none focus:border-orange-500"
                    />
                    <button
                      type="submit"
                      className="px-5 py-2.5 rounded-xl bg-orange-500 hover:bg-orange-400 text-black font-semibold text-xs transition"
                    >
                      Track
                    </button>
                  </div>
                </div>
              </form>
            )}

            {/* Order List */}
            {orders.length === 0 ? (
              <div className="bg-[#0b0b0f] border border-white/10 rounded-3xl p-16 text-center space-y-4">
                <p className="text-sm text-zinc-400">No orders found for the current session.</p>
                <button
                  onClick={() => setRoute('products')}
                  className="px-6 py-2.5 rounded-full bg-orange-500 text-black text-xs font-semibold"
                >
                  Start an Order
                </button>
              </div>
            ) : (
              <div className="space-y-5">
                {orders.map((ord) => {
                  const isCancelled = ord.customer_status === 'Cancelled' || ord.state === 'CANCELLED'
                  const currentStepIdx = STATUS_STEPS.indexOf(ord.customer_status as any)
                  return (
                    <div
                      key={ord.order_id}
                      className="bg-[#0b0b0f] border border-white/10 rounded-3xl p-6 space-y-5"
                    >
                      <div className="flex flex-wrap justify-between items-start gap-4">
                        <div>
                          <div className="flex items-center gap-3">
                            <span className="font-mono font-bold text-white text-base">{ord.order_id}</span>
                            <span className="text-[11px] font-mono uppercase px-2 py-0.5 rounded bg-white/[0.05] text-zinc-300">
                              {ord.order_type}
                            </span>
                          </div>
                          <div className="text-xs font-mono text-zinc-500 mt-1">
                            Invoice: {ord.invoice_ref || `INV-${ord.order_id}`} · Placed{' '}
                            {new Date(ord.created_at).toLocaleString()}
                          </div>
                        </div>
                        <div className="text-right">
                          <span
                            className={`inline-block text-xs font-mono font-semibold px-3 py-1 rounded-full border ${
                              isCancelled
                                ? 'bg-red-500/10 border-red-500/30 text-red-300'
                                : ord.customer_status === 'Completed'
                                ? 'bg-emerald-500/10 border-emerald-500/30 text-emerald-300'
                                : 'bg-orange-500/15 border-orange-500/35 text-orange-300'
                            }`}
                          >
                            {ord.customer_status}
                          </span>
                          <div className="text-sm font-mono font-bold text-white mt-1.5">
                            {formatInr(ord.total_paise)}
                          </div>
                        </div>
                      </div>

                      {/* 4-Step Customer Timeline */}
                      {!isCancelled && (
                        <div className="grid grid-cols-4 gap-2 pt-2">
                          {STATUS_STEPS.map((step, idx) => {
                            const reached = currentStepIdx >= idx
                            return (
                              <div key={step} className="space-y-1.5">
                                <div
                                  className={`h-1.5 rounded-full transition ${
                                    reached ? 'bg-orange-500' : 'bg-white/10'
                                  }`}
                                />
                                <div
                                  className={`text-[11px] font-mono ${
                                    reached ? 'text-white font-semibold' : 'text-zinc-500'
                                  }`}
                                >
                                  {step}
                                </div>
                              </div>
                            )
                          })}
                        </div>
                      )}

                      <div className="flex flex-wrap items-center justify-between gap-4 pt-3 border-t border-white/10 text-xs">
                        <div className="flex flex-wrap gap-3 font-mono text-zinc-300">
                          {Object.entries(ord.items || {}).map(([sku, q]) => (
                            <span key={sku} className="px-2.5 py-1 rounded-lg bg-[#050507] border border-white/10">
                              {sku}: {q}
                            </span>
                          ))}
                        </div>
                        <div className="flex items-center gap-4">
                          {!isCancelled && ord.customer_status !== 'Completed' && (
                            <span className="text-zinc-400 font-mono">
                              Est: {formatEta(ord.estimated_completion_at_ms)}
                            </span>
                          )}
                          {ord.can_cancel && (
                            <button
                              onClick={() => handleCancelOrder(ord.order_id)}
                              className="px-3.5 py-1.5 rounded-full border border-red-500/40 text-red-300 hover:bg-red-500/10 text-xs font-medium transition"
                            >
                              Cancel Order
                            </button>
                          )}
                        </div>
                      </div>
                      {ord.can_cancel && (
                        <div className="text-[11px] text-zinc-500">
                          Quantity changes require cancelling before production starts and placing a new order.
                        </div>
                      )}
                    </div>
                  )
                })}
              </div>
            )}
          </section>
        )}

        {/* ACCOUNT PAGE */}
        {route === 'account' && (
          <section className="max-w-4xl mx-auto px-6 py-16 space-y-8">
            <div>
              <span className="text-[11px] font-mono uppercase tracking-[0.2em] text-orange-400">Profile</span>
              <h1 className="text-4xl font-bold text-white mt-1">Customer Account</h1>
            </div>

            {currentUser ? (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
                <div className="bg-[#0b0b0f] border border-white/10 rounded-3xl p-6 space-y-4">
                  <div className="text-xs font-mono uppercase text-zinc-400">Identity</div>
                  <div className="space-y-1">
                    <div className="text-lg font-semibold text-white">{currentUser.email}</div>
                    <div className="text-xs font-mono text-zinc-500">UID: {currentUser.uid}</div>
                  </div>
                  <div className="pt-3 flex gap-3">
                    <button
                      onClick={() => setRoute('orders')}
                      className="px-4 py-2 rounded-full bg-white/[0.06] hover:bg-white/[0.12] text-xs font-medium text-white"
                    >
                      View Orders ({orders.length})
                    </button>
                    <button
                      onClick={() => setIsAuthModalOpen(true)}
                      className="px-4 py-2 rounded-full border border-white/15 text-xs font-medium text-zinc-300 hover:text-white"
                    >
                      Manage Session
                    </button>
                  </div>
                </div>

                {/* Secondary prototype simulated billing balance */}
                <div className="bg-[#0b0b0f] border border-white/10 rounded-3xl p-6 space-y-4">
                  <div className="flex justify-between items-center">
                    <span className="text-xs font-mono uppercase text-zinc-400">Simulated Prototype Balance</span>
                    <span className="text-[10px] font-mono text-zinc-500">Secondary</span>
                  </div>
                  <div className="text-3xl font-mono font-bold text-white">{formatInr(walletBalance)}</div>
                  <div className="flex gap-2 pt-1">
                    <button
                      onClick={() => handleTopUp(500000)}
                      className="px-4 py-2 rounded-full bg-white/[0.06] hover:bg-orange-500 hover:text-black text-xs font-medium text-zinc-200 transition"
                    >
                      + ₹5,000 Credit
                    </button>
                    <button
                      onClick={() => handleTopUp(1000000)}
                      className="px-4 py-2 rounded-full bg-white/[0.06] hover:bg-orange-500 hover:text-black text-xs font-medium text-zinc-200 transition"
                    >
                      + ₹10,000 Credit
                    </button>
                  </div>
                </div>
              </div>
            ) : (
              <div className="bg-[#0b0b0f] border border-white/10 rounded-3xl p-10 space-y-4">
                <h2 className="text-xl font-semibold text-white">Sign in or continue as a guest</h2>
                <p className="text-sm text-zinc-400 max-w-lg">
                  Create a customer account to save order history and notifications across sessions, or check out directly as a guest.
                </p>
                <div className="flex gap-3 pt-2">
                  <button
                    onClick={() => setIsAuthModalOpen(true)}
                    className="px-6 py-3 rounded-full bg-orange-500 hover:bg-orange-400 text-black font-semibold text-sm transition"
                  >
                    Sign In / Register
                  </button>
                  <button
                    onClick={() => setRoute('products')}
                    className="px-6 py-3 rounded-full bg-white/[0.05] hover:bg-white/[0.1] border border-white/10 text-white text-sm transition"
                  >
                    Shop as Guest
                  </button>
                </div>
              </div>
            )}
          </section>
        )}
      </main>

      {/* Editorial Footer */}
      <footer className="border-t border-white/10 py-10 px-6 text-xs text-zinc-500">
        <div className="max-w-7xl mx-auto flex flex-wrap justify-between items-center gap-4">
          <div className="flex items-center gap-2.5">
            <span className="w-2 h-2 rounded-full bg-orange-500" />
            <span className="font-mono uppercase tracking-widest text-zinc-400">AutoPack Manufacturing</span>
          </div>
          <div className="font-mono">
            3.0 mm Precision Borosilicate Spheres · Digital Twin Scheduled Fulfillment
          </div>
        </div>
      </footer>
    </div>
  )
}
