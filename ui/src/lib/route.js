import { useCallback, useEffect, useState } from 'react'

export const SCREENS = [
  { id: 'home',     hash: '#/',          label: 'Home' },
  { id: 'gestures', hash: '#/gestures',  label: 'Gestures' },
  { id: 'eyes',     hash: '#/eyes',      label: 'Eyes' },
  { id: 'profile',  hash: '#/profile',   label: 'Profile' },
]

function read() {
  const raw = window.location.hash.replace(/^#\/?/, '').split('?')[0]
  if (raw === '' || raw === 'home') return 'home'
  return SCREENS.some((s) => s.id === raw) ? raw : 'home'
}

export function useRoute() {
  const [screen, setScreen] = useState(() => read())

  useEffect(() => {
    const onHash = () => setScreen(read())
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  const go = useCallback((id) => {
    const target = SCREENS.find((s) => s.id === id) ?? SCREENS[0]
    if (window.location.hash !== target.hash) window.location.hash = target.hash
    else setScreen(target.id)
  }, [])

  return [screen, go]
}
