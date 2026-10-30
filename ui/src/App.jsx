/**
 * App — Aurora Glass shell.
 * Page grid: [80px rail | minmax(0,1fr) main]
 * Route transitions: AnimatePresence fade+slide 0.3s.
 * §9 row 14: win-blurred pauses ambient CSS.
 */
import React, { useState, useEffect, useCallback } from 'react'
import { Toaster } from 'sonner'
import * as TooltipPrimitive from '@radix-ui/react-tooltip'
import { AnimatePresence, motion } from 'motion/react'

import Backdrop from '@/components/shell/Backdrop'
import Dock from '@/components/shell/Dock'
import CommandPalette from '@/components/shell/CommandPalette'
import Home from '@/screens/Home'
import Gestures from '@/screens/Gestures'
import Eyes from '@/screens/Eyes'
import Profile from '@/screens/Profile'
import { useRoute } from '@/lib/route'
import { useWindowFocus } from '@/lib/hooks'

const VIEWS = { home: Home, gestures: Gestures, eyes: Eyes, profile: Profile }

export default function App() {
  const [screen, go] = useRoute()
  const [paletteOpen, setPaletteOpen] = useState(false)
  const focused = useWindowFocus()
  const View = VIEWS[screen] ?? Home

  useEffect(() => {
    const h = (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key === 'k') {
        e.preventDefault()
        setPaletteOpen(p => !p)
      }
    }
    window.addEventListener('keydown', h)
    return () => window.removeEventListener('keydown', h)
  }, [])

  const nav = useCallback((id) => { go(id); setPaletteOpen(false) }, [go])

  return (
    <TooltipPrimitive.Provider delayDuration={300} skipDelayDuration={100}>
      <div
        className={focused ? '' : 'win-blurred'}
        style={{
          height: '100vh',
          overflow: 'hidden',
          display: 'grid',
          /* Column 1: dock pill area (80px). Column 2: all the main content. */
          gridTemplateColumns: '80px minmax(0,1fr)',
        }}
      >
        <Backdrop />

        {/* Column 1: Dock */}
        <div style={{ position: 'relative', zIndex: 50, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
          <Dock screen={screen} onNavigate={nav} onOpenPalette={() => setPaletteOpen(true)} />
        </div>

        {/* Column 2: Screen content with route transitions */}
        <main style={{ position: 'relative', zIndex: 10, overflow: 'hidden', minWidth: 0 }}>
          <AnimatePresence mode="wait">
            <motion.div
              key={screen}
              initial={{ opacity: 0, y: 18 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -14 }}
              transition={{ duration: 0.3, ease: [0.2, 0.8, 0.2, 1] }}
              style={{ height: '100%' }}
            >
              <View onNavigate={nav} />
            </motion.div>
          </AnimatePresence>
        </main>

        <CommandPalette open={paletteOpen} onClose={() => setPaletteOpen(false)} onNavigate={nav} />
      </div>

      <Toaster
        theme="dark"
        position="bottom-right"
        offset={16}
        gap={8}
        toastOptions={{
          style: {
            background: 'linear-gradient(145deg,rgba(255,255,255,.14),rgba(255,255,255,.05))',
            backdropFilter: 'blur(24px)',
            border: '1px solid rgba(255,255,255,.12)',
            color: '#fff',
            fontFamily: 'var(--font-ui)',
            fontSize: '.8125rem',
            borderRadius: '22px',
            boxShadow: '0 12px 40px rgba(6,2,30,.6)',
          },
        }}
      />
    </TooltipPrimitive.Provider>
  )
}
