/**
 * useHeldValue — prevents flicker by holding a value for a minimum time.
 * §9 row 9: pose chips hold each pose for at least 250 ms.
 */
import { useState, useEffect, useRef } from 'react'

export function useHeldValue(v, holdMs = 250) {
  const [shown, setShown] = useState(v)
  const t0 = useRef(0)

  useEffect(() => {
    const wait = Math.max(0, holdMs - (performance.now() - t0.current))
    const id = setTimeout(() => {
      setShown(v)
      t0.current = performance.now()
    }, wait)
    return () => clearTimeout(id)
  }, [v, holdMs])

  return shown
}

/**
 * useWindowFocus — §9 row 14: pause animations when window is hidden/blurred.
 * Returns true when window is focused and visible.
 */
export function useWindowFocus() {
  const [focused, setFocused] = useState(
    typeof document !== 'undefined' ? !document.hidden : true
  )

  useEffect(() => {
    const onVis = () => setFocused(!document.hidden)
    const onFocus = () => setFocused(true)
    const onBlur = () => setFocused(false)
    document.addEventListener('visibilitychange', onVis)
    window.addEventListener('focus', onFocus)
    window.addEventListener('blur', onBlur)
    return () => {
      document.removeEventListener('visibilitychange', onVis)
      window.removeEventListener('focus', onFocus)
      window.removeEventListener('blur', onBlur)
    }
  }, [])

  return focused
}
