/**
 * Eyes — Aurora Glass.
 * All slide content floats directly on the main app background (transparent frames).
 * 6 unique animated scenes, no inner background boxes.
 */
import { useState, useRef, useEffect, useCallback } from 'react'
import { ChevronLeft, ChevronRight } from 'lucide-react'
import { useSystemStatus } from '@/lib/system-status'
import Toggle from '@/components/ds/Toggle'

const SLIDE_MS = 5000
const DWELL_R  = 18
const DWELL_C  = 2 * Math.PI * DWELL_R
const sleep    = ms => new Promise(r => setTimeout(r, ms))

/* ═══════════════════════════════════════ SLIDE 1 — Live Eye ══════════*/
function SlideLiveEye({ active }) {
  const irisRef  = useRef(null)
  const pupilRef = useRef(null)
  const trailRef = useRef([])
  const rafRef   = useRef(null)
  const [blink, setBlink] = useState(false)

  useEffect(() => {
    if (!active) return
    const t = setInterval(() => {
      setBlink(true)
      setTimeout(() => setBlink(false), 150)
    }, 3400)
    return () => clearInterval(t)
  }, [active])

  useEffect(() => {
    if (!active) { cancelAnimationFrame(rafRef.current); return }
    const s = performance.now()
    const tick = () => {
      const t = (performance.now() - s) / 1000
      const ix = 50 + 18 * Math.sin(t * 0.52)
      const iy = 50 + 10 * Math.sin(t * 0.78 + 1)
      if (irisRef.current) {
        irisRef.current.setAttribute('cx', `${ix}%`)
        irisRef.current.setAttribute('cy', `${iy}%`)
      }
      const r = 11 + 3 * Math.sin(t * 0.4)
      if (pupilRef.current) pupilRef.current.setAttribute('r', r)
      trailRef.current.forEach((el, i) => {
        if (!el) return
        const d = (i + 1) * 0.07
        const tx = 50 + 18 * Math.sin((t - d) * 0.52)
        const ty = 50 + 10 * Math.sin((t - d) * 0.78 + 1)
        el.setAttribute('cx', `${tx}%`)
        el.setAttribute('cy', `${ty}%`)
        el.setAttribute('opacity', `${0.45 - i * 0.08}`)
      })
      rafRef.current = requestAnimationFrame(tick)
    }
    rafRef.current = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(rafRef.current)
  }, [active])

  return (
    <div style={{ flex: 1, position: 'relative', overflow: 'hidden', background: 'transparent' }}>
      <svg width="100%" height="100%" viewBox="0 0 400 300" preserveAspectRatio="xMidYMid meet">
        <defs>
          <clipPath id="eye-clip">
            <ellipse cx={200} cy={150} rx={132} ry={72} />
          </clipPath>
          <radialGradient id="iris-grad" cx="38%" cy="35%" r="60%">
            <stop offset="0%"   stopColor="#22d3ee" stopOpacity="0.95"/>
            <stop offset="45%"  stopColor="#8b5cf6" stopOpacity="0.85"/>
            <stop offset="100%" stopColor="#060214" stopOpacity="1"/>
          </radialGradient>
          <radialGradient id="sclera-grad" cx="50%" cy="40%" r="55%">
            <stop offset="0%"   stopColor="rgba(255,255,255,.16)"/>
            <stop offset="100%" stopColor="rgba(8,5,28,.75)"/>
          </radialGradient>
          <filter id="iris-glow">
            <feGaussianBlur stdDeviation="3" result="blur"/>
            <feMerge><feMergeNode in="blur"/><feMergeNode in="SourceGraphic"/></feMerge>
          </filter>
          <filter id="eye-glow">
            <feGaussianBlur stdDeviation="8" result="blur"/>
            <feMerge><feMergeNode in="blur"/><feMergeNode in="SourceGraphic"/></feMerge>
          </filter>
        </defs>

        {/* Ambient glow halos behind the eye */}
        <ellipse cx={200} cy={150} rx={155} ry={95} fill="rgba(34,211,238,.05)"/>
        <ellipse cx={200} cy={150} rx={142} ry={82}
          fill="none" stroke="rgba(34,211,238,.18)" strokeWidth={1.5}
          style={{ animation: active ? 'ring-pulse 3.2s ease-out infinite' : 'none' }}/>
        <ellipse cx={200} cy={150} rx={152} ry={92}
          fill="none" stroke="rgba(139,92,246,.10)" strokeWidth={1}
          style={{ animation: active ? 'ring-pulse 3.2s ease-out infinite 1s' : 'none' }}/>

        {/* Blink lid — top */}
        <g style={{
          transform: blink ? 'scaleY(1)' : 'scaleY(0)',
          transformOrigin: '200px 82px',
          transition: 'transform 0.07s ease-in',
        }}>
          <path d="M 68 150 Q 200 82 332 150" fill="rgba(8,5,28,.98)"/>
        </g>
        {/* Blink lid — bottom */}
        <g style={{
          transform: blink ? 'scaleY(1)' : 'scaleY(0)',
          transformOrigin: '200px 218px',
          transition: 'transform 0.07s ease-in',
        }}>
          <path d="M 68 150 Q 200 218 332 150" fill="rgba(8,5,28,.98)"/>
        </g>

        {/* Sclera + iris clipped to almond */}
        <g clipPath="url(#eye-clip)">
          <ellipse cx={200} cy={150} rx={132} ry={72} fill="url(#sclera-grad)"/>

          {/* Gaze trail */}
          {Array.from({length:4}, (_,i) => (
            <circle key={i} ref={el => trailRef.current[i] = el}
              r={5-i} fill="rgba(34,211,238,0.55)" cx="50%" cy="50%"/>
          ))}

          {/* Iris */}
          <circle ref={irisRef} r={34} fill="url(#iris-grad)" cx="50%" cy="50%"
            filter="url(#iris-glow)"/>
          <circle ref={irisRef} r={24} fill="none" stroke="rgba(139,92,246,.35)" strokeWidth={1.5} cx="50%" cy="50%"/>
          <circle ref={irisRef} r={16} fill="none" stroke="rgba(34,211,238,.22)" strokeWidth={1} cx="50%" cy="50%"/>
          {/* Pupil */}
          <circle ref={pupilRef} r={12} fill="#040110" cx="50%" cy="50%"/>
          {/* Highlight */}
          <circle cx="44%" cy="44%" r={5} fill="rgba(255,255,255,.55)"/>
          <circle cx="46%" cy="43%" r={2} fill="rgba(255,255,255,.3)"/>
        </g>

        {/* Eyelid lines */}
        <path d="M 68 150 Q 200 82 332 150"  fill="none" stroke="rgba(255,255,255,.22)" strokeWidth={1.5}/>
        <path d="M 68 150 Q 200 218 332 150" fill="none" stroke="rgba(255,255,255,.12)" strokeWidth={1}/>
        <circle cx={68}  cy={150} r={3} fill="rgba(255,255,255,.28)"/>
        <circle cx={332} cy={150} r={3} fill="rgba(255,255,255,.28)"/>
      </svg>

      {/* Horizontal scan line */}
      <div style={{
        position: 'absolute', top: '50%', left: 0, right: 0, height: 1,
        background: 'linear-gradient(90deg,transparent,rgba(34,211,238,.3),transparent)',
        animation: active ? 'pt-scan 2.6s ease-in-out infinite' : 'none',
      }}/>
    </div>
  )
}

/* ═══════════════════════════════════════ SLIDE 2 — Calibration Plane ═*/
const PTS9 = (() => {
  const pts = []
  for (let r=0;r<3;r++) for (let c=0;c<3;c++) pts.push({x:16+c*34,y:16+r*34,i:r*3+c})
  return pts
})()

function SlideCalibPlane({ active }) {
  const [step, setStep]   = useState(0)
  const [dwell, setDwell] = useState(0)
  const dotRef  = useRef(null)
  const rafRef  = useRef(null)

  useEffect(() => {
    if (!active) return
    setStep(0)
    const t = setInterval(() => setStep(s => (s+1)%9), 2200)
    return () => clearInterval(t)
  }, [active])

  useEffect(() => {
    setDwell(0)
    const t = setInterval(() => setDwell(d => d >= 1 ? 0 : d + 1/(2200/80)), 80)
    return () => clearInterval(t)
  }, [step])

  useEffect(() => {
    if (!active) { cancelAnimationFrame(rafRef.current); return }
    const s = performance.now()
    const tick = () => {
      const t = (performance.now()-s)/1000
      if (dotRef.current) {
        dotRef.current.style.left = `${50+28*Math.sin(t*.5)}%`
        dotRef.current.style.top  = `${50+16*Math.sin(t*.8+.7)}%`
      }
      rafRef.current = requestAnimationFrame(tick)
    }
    rafRef.current = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(rafRef.current)
  }, [active])

  return (
    <div style={{
      flex: 1, position: 'relative',
      perspective: '1000px', perspectiveOrigin: '50% 38%',
      overflow: 'hidden', background: 'transparent',
    }}>
      <div style={{
        position: 'absolute', inset: '8% 6% 12%',
        transform: 'rotateX(42deg) rotateZ(-5deg)',
        transformOrigin: 'center',
        borderRadius: 24,
        background: 'linear-gradient(145deg,rgba(255,255,255,.07),rgba(8,5,28,.75))',
        border: '1px solid rgba(255,255,255,.11)',
        boxShadow: '0 36px 70px rgba(0,0,0,.45)',
        overflow: 'hidden',
      }}>
        <svg style={{position:'absolute',inset:0,width:'100%',height:'100%',opacity:.14}}>
          <defs>
            <pattern id="cg2" width="34" height="34" patternUnits="userSpaceOnUse">
              <path d="M 34 0 L 0 0 0 34" fill="none" stroke="white" strokeWidth=".7"/>
            </pattern>
          </defs>
          <rect width="100%" height="100%" fill="url(#cg2)"/>
        </svg>
        <div style={{position:'absolute',inset:0,
          background:'radial-gradient(ellipse at 50% 50%,rgba(139,92,246,.12),transparent 65%)'}}/>

        {PTS9.map(p => {
          const done  = p.i < step
          const isAct = p.i === step
          return (
            <div key={p.i} style={{
              position:'absolute', left:`${p.x}%`, top:`${p.y}%`,
              transform:'translate(-50%,-50%)',
            }}>
              {isAct ? (
                <div style={{position:'relative',width:44,height:44,display:'flex',alignItems:'center',justifyContent:'center'}}>
                  <svg viewBox="0 0 44 44" style={{position:'absolute',inset:0,transform:'rotate(-90deg)'}}>
                    <circle cx={22} cy={22} r={DWELL_R} fill="none" stroke="rgba(255,255,255,.12)" strokeWidth={2.5}/>
                    <circle cx={22} cy={22} r={DWELL_R} fill="none" stroke="#22d3ee" strokeWidth={2.5}
                      strokeLinecap="round"
                      strokeDasharray={DWELL_C}
                      strokeDashoffset={DWELL_C*(1-dwell)}
                      style={{transition:'stroke-dashoffset .09s linear'}}/>
                  </svg>
                  <div style={{position:'absolute',inset:-6,borderRadius:'50%',
                    border:'1.5px solid rgba(34,211,238,.35)',animation:'ring-pulse 1.5s ease-out infinite'}}/>
                  <div style={{width:11,height:11,borderRadius:'50%',background:'#22d3ee',
                    boxShadow:'0 0 12px #22d3ee,0 0 24px rgba(34,211,238,.4)'}}/>
                </div>
              ) : (
                <div style={{
                  width:done?12:8, height:done?12:8, borderRadius:'50%',
                  background:done?'rgba(255,255,255,.85)':'rgba(255,255,255,.2)',
                  boxShadow:done?'0 0 8px rgba(255,255,255,.5)':'none',
                  transition:'all .4s cubic-bezier(.2,.8,.2,1)',
                }}/>
              )}
            </div>
          )
        })}

        <div ref={dotRef} style={{
          position:'absolute', width:10, height:10, borderRadius:'50%',
          background:'var(--color-amber)',
          boxShadow:'0 0 10px var(--color-amber)',
          transform:'translate(-50%,-50%)', pointerEvents:'none', zIndex:10,
        }}/>
      </div>

      <div style={{
        position:'absolute', bottom:10, left:'50%', transform:'translateX(-50%)',
        display:'flex', alignItems:'center', gap:6,
        padding:'5px 14px', borderRadius:999,
        background:'rgba(0,0,0,.45)', backdropFilter:'blur(10px)',
        border:'1px solid rgba(255,255,255,.1)',
      }}>
        {PTS9.map((_,i) => (
          <div key={i} style={{
            borderRadius:999, width:i===step?18:6, height:6,
            background:i<step?'#22d3ee':i===step?'linear-gradient(90deg,#22d3ee,#8b5cf6)':'rgba(255,255,255,.2)',
            transition:'all .4s cubic-bezier(.2,.8,.2,1)',
          }}/>
        ))}
      </div>
    </div>
  )
}

/* ═══════════════════════════════════════ SLIDE 3 — Gaze Heatmap ══════*/
const HEAT_SPOTS = [
  {x:22,y:25,r:55,color:'#8b5cf6',delay:0},
  {x:70,y:20,r:42,color:'#22d3ee',delay:.6},
  {x:50,y:52,r:70,color:'#ff4fa3',delay:.25},
  {x:25,y:75,r:46,color:'#ffb347',delay:1.0},
  {x:76,y:68,r:50,color:'#34d399',delay:.45},
  {x:62,y:36,r:36,color:'#22d3ee',delay:1.3},
]

function SlideHeatmap({ active }) {
  return (
    <div style={{ flex:1, position:'relative', overflow:'hidden', background:'transparent' }}>
      {/* Heat blobs float directly on the app bg */}
      {HEAT_SPOTS.map((s,i) => (
        <div key={i} style={{
          position:'absolute',
          left:`${s.x}%`, top:`${s.y}%`,
          width:s.r*2.4, height:s.r*2.4,
          borderRadius:'50%',
          transform:'translate(-50%,-50%)',
          background:`radial-gradient(circle, ${s.color}50 0%, ${s.color}1a 45%, transparent 70%)`,
          animation:active?`heat-pulse 2.5s ease-in-out ${s.delay}s infinite alternate`:'none',
          pointerEvents:'none',
        }}/>
      ))}

      {/* Gaze path connecting the hotspots */}
      <svg style={{position:'absolute',inset:0,width:'100%',height:'100%',overflow:'visible',pointerEvents:'none'}}>
        <polyline
          points={HEAT_SPOTS.map(s=>`${s.x}%,${s.y}%`).join(' ')}
          fill="none"
          stroke="rgba(255,255,255,.18)" strokeWidth={1.5}
          strokeDasharray="5 5"/>
        {HEAT_SPOTS.map((s,i)=>(
          <circle key={i} cx={`${s.x}%`} cy={`${s.y}%`} r={4}
            fill={s.color} opacity={.75}
            style={{filter:`drop-shadow(0 0 5px ${s.color})`}}/>
        ))}
      </svg>

      {/* Intensity legend — bottom right, minimal */}
      <div style={{
        position:'absolute', bottom:12, right:14,
        display:'flex', flexDirection:'column', gap:5,
      }}>
        {[['#ff4fa3','High'],['#ffb347','Med'],['#8b5cf6','Low']].map(([c,l])=>(
          <div key={l} style={{display:'flex',alignItems:'center',gap:7}}>
            <div style={{width:22,height:6,borderRadius:3,background:c,opacity:.75}}/>
            <span style={{fontSize:10,fontWeight:600,color:'rgba(255,255,255,.4)'}}>{l}</span>
          </div>
        ))}
      </div>
    </div>
  )
}

/* ═══════════════════════════════════════ SLIDE 4 — Dwell Click ═══════*/
function SlideDwellClick({ active }) {
  const [phase,  setPhase]  = useState('wait')
  const [prog,   setProg]   = useState(0)
  const [clicks, setClicks] = useState(0)

  useEffect(() => {
    if (!active) { setPhase('wait'); setProg(0); return }
    let cancelled = false
    const run = async () => {
      while (!cancelled) {
        setPhase('wait'); setProg(0)
        await sleep(800)
        if (cancelled) break
        setPhase('filling')
        const fillStart = Date.now()
        await new Promise(res => {
          const t = setInterval(() => {
            const p = Math.min(1,(Date.now()-fillStart)/1600)
            setProg(p)
            if (p>=1) { clearInterval(t); res() }
          }, 30)
        })
        if (cancelled) break
        setPhase('click'); setClicks(c=>c+1)
        await sleep(620)
        if (cancelled) break
        setPhase('cooldown')
        await sleep(450)
      }
    }
    run()
    return () => { cancelled = true }
  }, [active])

  const r=54, circ=2*Math.PI*r

  return (
    <div style={{
      flex:1, display:'flex', flexDirection:'column',
      alignItems:'center', justifyContent:'center', gap:24,
      background:'transparent', position:'relative', overflow:'hidden',
    }}>
      {/* Click counter — top right */}
      <div style={{
        position:'absolute', top:14, right:14,
        padding:'4px 12px', borderRadius:999,
        background:'rgba(139,92,246,.18)',
        border:'1px solid rgba(139,92,246,.32)',
        fontSize:12, fontWeight:700, color:'#c4b5fd',
      }}>{clicks} click{clicks!==1?'s':''}</div>

      {/* Target */}
      <div style={{position:'relative',width:150,height:150}}>
        <svg viewBox="0 0 150 150" width={150} height={150}
          style={{position:'absolute',inset:0,transform:'rotate(-90deg)'}}>
          <circle cx={75} cy={75} r={r}
            fill="none" stroke="rgba(255,255,255,.07)" strokeWidth={7}/>
          <circle cx={75} cy={75} r={r}
            fill="none"
            stroke={phase==='click'?'#34d399':'#8b5cf6'} strokeWidth={7}
            strokeLinecap="round"
            strokeDasharray={circ} strokeDashoffset={circ*(1-prog)}
            style={{
              transition:'stroke-dashoffset .03s linear,stroke .3s',
              filter:`drop-shadow(0 0 8px ${phase==='click'?'#34d399':'#8b5cf6'})`,
            }}/>
        </svg>

        {/* Click ripples */}
        {phase==='click' && [0,1,2].map(i=>(
          <div key={i} style={{
            position:'absolute', inset:-i*14,
            borderRadius:'50%',
            border:'2px solid rgba(52,211,153,.5)',
            animation:'ring-pulse .9s ease-out forwards',
            animationDelay:`${i*.13}s`,
          }}/>
        ))}

        {/* Inner circle */}
        <div style={{
          position:'absolute', inset:14,
          borderRadius:'50%',
          background:phase==='click'
            ?'linear-gradient(135deg,rgba(52,211,153,.3),rgba(5,150,105,.2))'
            :'linear-gradient(135deg,rgba(139,92,246,.2),rgba(255,79,163,.12))',
          border:`1.5px solid ${phase==='click'?'rgba(52,211,153,.45)':'rgba(139,92,246,.3)'}`,
          display:'flex', flexDirection:'column', alignItems:'center', justifyContent:'center',
          boxShadow:phase==='click'?'0 0 32px rgba(52,211,153,.4)':'0 0 24px rgba(139,92,246,.2)',
          transform:phase==='click'?'scale(.93)':'scale(1)',
          transition:'all .2s cubic-bezier(.2,.8,.2,1)',
        }}>
          {/* Eye SVG icon instead of emoji */}
          <svg viewBox="0 0 40 28" width={36} height={25}>
            <path d="M 2 14 Q 20 2 38 14 Q 20 26 2 14 Z"
              fill="none" stroke={phase==='click'?'#34d399':'rgba(255,255,255,.5)'} strokeWidth={1.8}/>
            <circle cx={20} cy={14} r={6}
              fill="none" stroke={phase==='click'?'#34d399':'rgba(255,255,255,.5)'} strokeWidth={1.8}/>
            <circle cx={20} cy={14} r={2.5}
              fill={phase==='click'?'#34d399':'rgba(255,255,255,.4)'}/>
          </svg>
          <span style={{
            fontSize:9, fontWeight:700, marginTop:5,
            color:phase==='click'?'rgba(255,255,255,.85)':'rgba(255,255,255,.4)',
            letterSpacing:'.1em',
          }}>
            {phase==='click'?'CLICKED':phase==='filling'?'DWELLING':'LOOK HERE'}
          </span>
        </div>
      </div>

      {/* Status label */}
      <div style={{
        padding:'6px 20px', borderRadius:999,
        background:'rgba(255,255,255,.06)',
        border:'1px solid rgba(255,255,255,.1)',
        fontSize:12, fontWeight:600, color:'rgba(255,255,255,.55)',
      }}>
        {phase==='wait'    ? 'Look at the target to begin' :
         phase==='filling' ? `Holding gaze — ${Math.round(prog*100)}%` :
         phase==='click'   ? '✓ Click fired hands-free' : 'Resetting...'}
      </div>
    </div>
  )
}

/* ═══════════════════════════════════════ SLIDE 5 — Precision Target ══*/
function SlidePrecision({ active }) {
  const dotRef  = useRef(null)
  const rafRef  = useRef(null)
  const [score, setScore] = useState(0)

  useEffect(() => {
    if (!active) { cancelAnimationFrame(rafRef.current); setScore(0); return }
    const s = performance.now()
    const tick = () => {
      const t = (performance.now()-s)/1000
      const progress = (t%8)/8
      const radius = 42*(1-progress)
      const angle  = t*1.9
      const x = 50 + radius*Math.cos(angle)
      const y = 50 + radius*Math.sin(angle)
      if (dotRef.current) {
        dotRef.current.style.left=`${x}%`
        dotRef.current.style.top =`${y}%`
      }
      rafRef.current = requestAnimationFrame(tick)
    }
    rafRef.current = requestAnimationFrame(tick)
    const st = setInterval(()=>setScore(sc=>Math.min(100,sc+2)),180)
    return ()=>{ cancelAnimationFrame(rafRef.current); clearInterval(st) }
  }, [active])

  const rings=[
    {r:'43%',border:'rgba(255,107,129,.28)',glow:'rgba(255,107,129,.08)'},
    {r:'30%',border:'rgba(255,179,71,.3)',  glow:'rgba(255,179,71,.08)'},
    {r:'19%',border:'rgba(34,211,238,.35)', glow:'rgba(34,211,238,.10)'},
    {r:'10%',border:'rgba(52,211,153,.45)', glow:'rgba(52,211,153,.12)'},
  ]

  return (
    <div style={{flex:1,position:'relative',overflow:'hidden',background:'transparent'}}>
      {/* Rings */}
      {rings.map((ring,i)=>(
        <div key={i} style={{
          position:'absolute', left:'50%', top:'50%',
          width:ring.r, height:ring.r,
          transform:'translate(-50%,-50%)',
          borderRadius:'50%',
          background:ring.glow,
          border:`1.5px solid ${ring.border}`,
          boxShadow:`0 0 ${14+i*6}px ${ring.border}`,
        }}/>
      ))}

      {/* Crosshair */}
      <div style={{position:'absolute',left:'50%',top:'8%',bottom:'8%',
        width:1,background:'rgba(255,255,255,.06)',transform:'translateX(-50%)'}}/>
      <div style={{position:'absolute',top:'50%',left:'8%',right:'8%',
        height:1,background:'rgba(255,255,255,.06)',transform:'translateY(-50%)'}}/>

      {/* Gaze dot (rAF) */}
      <div ref={dotRef} style={{
        position:'absolute', width:14, height:14, borderRadius:'50%',
        background:'radial-gradient(circle,#fff 20%,#22d3ee 70%)',
        transform:'translate(-50%,-50%)',
        boxShadow:'0 0 0 3px rgba(34,211,238,.3),0 0 18px rgba(34,211,238,.7)',
        pointerEvents:'none', zIndex:10,
      }}/>

      {/* Score */}
      <div style={{position:'absolute',top:14,left:16,display:'flex',flexDirection:'column',gap:2}}>
        <div style={{fontSize:10,fontWeight:700,letterSpacing:'.1em',
          color:'rgba(255,255,255,.3)',textTransform:'uppercase'}}>Score</div>
        <div style={{
          fontFamily:'monospace',fontSize:30,fontWeight:800,lineHeight:1,
          background:'linear-gradient(135deg,#22d3ee,#34d399)',
          WebkitBackgroundClip:'text',WebkitTextFillColor:'transparent',backgroundClip:'text',
        }}>{score}</div>
      </div>

      {/* Accuracy badge */}
      <div style={{
        position:'absolute', bottom:14, left:'50%', transform:'translateX(-50%)',
        padding:'5px 18px', borderRadius:999,
        background:'rgba(0,0,0,.4)', backdropFilter:'blur(8px)',
        border:'1px solid rgba(34,211,238,.22)',
        fontSize:11, fontWeight:700, color:'#22d3ee', whiteSpace:'nowrap',
      }}>94 px median error</div>
    </div>
  )
}

/* ═══════════════════════════════════════ SLIDE 6 — AI Pipeline ════════*/
// SVG-drawn icons (no emoji)
const PIPE_NODES = [
  {
    id:'cam', x:10, y:50, label:'Camera', color:'#22d3ee',
    icon:(c)=>(
      <g>
        <rect x={c.x-12} y={c.y-8} width={24} height={16} rx={3}
          fill="none" stroke={c.color} strokeWidth={1.8}/>
        <circle cx={c.x} cy={c.y} r={5}
          fill="none" stroke={c.color} strokeWidth={1.5}/>
        <polygon points={`${c.x+12},${c.y-5} ${c.x+18},${c.y-8} ${c.x+18},${c.y+8} ${c.x+12},${c.y+5}`}
          fill="none" stroke={c.color} strokeWidth={1.5}/>
      </g>
    )
  },
  {
    id:'mesh', x:30, y:50, label:'Face Mesh', color:'#8b5cf6',
    icon:(c)=>(
      <g>
        {/* Face oval with mesh lines */}
        <ellipse cx={c.x} cy={c.y} rx={12} ry={15}
          fill="none" stroke={c.color} strokeWidth={1.5}/>
        <line x1={c.x-12} y1={c.y} x2={c.x+12} y2={c.y}
          stroke={c.color} strokeWidth={.8} strokeOpacity={.6}/>
        <line x1={c.x} y1={c.y-15} x2={c.x} y2={c.y+15}
          stroke={c.color} strokeWidth={.8} strokeOpacity={.6}/>
        <circle cx={c.x-5} cy={c.y-4} r={2} fill={c.color} opacity={.8}/>
        <circle cx={c.x+5} cy={c.y-4} r={2} fill={c.color} opacity={.8}/>
        <path d={`M ${c.x-4} ${c.y+5} Q ${c.x} ${c.y+9} ${c.x+4} ${c.y+5}`}
          fill="none" stroke={c.color} strokeWidth={1.2}/>
      </g>
    )
  },
  {
    id:'ml', x:50, y:50, label:'Ridge ML', color:'#ff4fa3',
    icon:(c)=>(
      <g>
        {/* Neural net nodes */}
        {[[-9,-9],[-9,0],[-9,9],[0,-5],[0,5],[9,0]].map(([dx,dy],i)=>(
          <circle key={i} cx={c.x+dx} cy={c.y+dy} r={3}
            fill="none" stroke={c.color} strokeWidth={1.4}/>
        ))}
        {[[-9,-9],[0,-5],[-9,0],[0,-5],[-9,0],[0,5],[-9,9],[0,5],[0,-5],[9,0],[0,5],[9,0]].reduce((acc,pt,i,arr)=>{
          if(i%2===0) acc.push(<line key={i} x1={c.x+pt[0]} y1={c.y+pt[1]}
            x2={c.x+arr[i+1][0]} y2={c.y+arr[i+1][1]}
            stroke={c.color} strokeWidth={.7} strokeOpacity={.4}/>)
          return acc
        },[])}
      </g>
    )
  },
  {
    id:'cursor', x:70, y:50, label:'Cursor', color:'#ffb347',
    icon:(c)=>(
      <g>
        {/* Arrow cursor shape */}
        <polygon
          points={`${c.x-8},${c.y-10} ${c.x+8},${c.y} ${c.x},${c.y+2} ${c.x+4},${c.y+12} ${c.x},${c.y+10} ${c.x-4},${c.y+14} ${c.x-8},${c.y+4}`}
          fill="none" stroke={c.color} strokeWidth={1.6} strokeLinejoin="round"/>
      </g>
    )
  },
  {
    id:'os', x:88, y:50, label:'OS / Win32', color:'#34d399',
    icon:(c)=>(
      <g>
        {/* Monitor */}
        <rect x={c.x-13} y={c.y-10} width={26} height={18} rx={2}
          fill="none" stroke={c.color} strokeWidth={1.7}/>
        <line x1={c.x} y1={c.y+8} x2={c.x} y2={c.y+14}
          stroke={c.color} strokeWidth={1.5}/>
        <line x1={c.x-6} y1={c.y+14} x2={c.x+6} y2={c.y+14}
          stroke={c.color} strokeWidth={1.5}/>
        {/* Screen content suggestion */}
        <line x1={c.x-7} y1={c.y-4} x2={c.x+4} y2={c.y-4}
          stroke={c.color} strokeWidth={.9} strokeOpacity={.5}/>
        <line x1={c.x-7} y1={c.y}   x2={c.x+1} y2={c.y}
          stroke={c.color} strokeWidth={.9} strokeOpacity={.5}/>
      </g>
    )
  },
]

function SlideAIPipeline({ active }) {
  const [particles, setParticles] = useState([])
  const pid = useRef(0)
  const [now, setNow] = useState(Date.now())

  useEffect(() => {
    if (!active) { setParticles([]); return }
    const t = setInterval(() => {
      setParticles(ps => [...ps.slice(-24), {id: pid.current++, start: Date.now()}])
    }, 260)
    const r = setInterval(() => setNow(Date.now()), 32)
    return () => { clearInterval(t); clearInterval(r) }
  }, [active])

  // Convert viewport % positions to SVG coords (viewBox 0 0 100 100)
  const svgNodes = PIPE_NODES.map(n => ({...n, sx: n.x, sy: n.y}))

  return (
    <div style={{flex:1,position:'relative',overflow:'hidden',background:'transparent'}}>
      {/* Dot-grid background */}
      <svg style={{position:'absolute',inset:0,width:'100%',height:'100%',opacity:.05}}>
        <defs>
          <pattern id="dpg" width="22" height="22" patternUnits="userSpaceOnUse">
            <circle cx={11} cy={11} r={1} fill="white"/>
          </pattern>
        </defs>
        <rect width="100%" height="100%" fill="url(#dpg)"/>
      </svg>

      {/* Pipeline SVG — full viewport */}
      <svg
        viewBox="0 0 100 100"
        width="100%" height="100%"
        preserveAspectRatio="xMidYMid meet"
        style={{position:'absolute',inset:0,overflow:'visible'}}
      >
        {/* Connecting dashed lines */}
        {svgNodes.slice(0,-1).map((n,i)=>{
          const nx=svgNodes[i+1]
          return (
            <line key={n.id}
              x1={n.sx} y1={n.sy} x2={nx.sx} y2={nx.sy}
              stroke={`${n.color}30`} strokeWidth={.6}
              strokeDasharray="1.5 1.5"/>
          )
        })}

        {/* Animated particles */}
        {particles.map(p => {
          const elapsed = (now - p.start) / 3200
          const pct = Math.min(1, elapsed)
          const seg = Math.min(svgNodes.length-2, Math.floor(pct*(svgNodes.length-1)))
          const segT = pct*(svgNodes.length-1)-seg
          const from = svgNodes[seg]
          const to   = svgNodes[Math.min(svgNodes.length-1,seg+1)]
          const px   = from.sx+(to.sx-from.sx)*segT
          const py   = from.sy+(to.sy-from.sy)*segT
          const op   = pct>0.88 ? (1-pct)*8 : 1
          return (
            <circle key={p.id} cx={px} cy={py} r={1.4}
              fill={from.color} opacity={op}
              style={{filter:`drop-shadow(0 0 2px ${from.color})`}}/>
          )
        })}

        {/* Node icon + glow */}
        {svgNodes.map(n=>(
          <g key={n.id}>
            {/* Glow halo */}
            <circle cx={n.sx} cy={n.sy} r={14}
              fill={`${n.color}12`}
              stroke={`${n.color}30`} strokeWidth={.8}/>
            {/* Icon (SVG drawn) */}
            {n.icon(n)}
          </g>
        ))}

        {/* Labels below each node */}
        {svgNodes.map(n=>(
          <text key={`lbl-${n.id}`}
            x={n.sx} y={n.sy+22} textAnchor="middle"
            fill={n.color} fontSize={3.5} fontWeight={700}
            fontFamily="'Sora',sans-serif"
            letterSpacing=".3"
            style={{textTransform:'uppercase'}}
          >{n.label}</text>
        ))}
      </svg>

      {/* Latency stats strip — bottom */}
      <div style={{
        position:'absolute', bottom:12, left:'50%', transform:'translateX(-50%)',
        display:'flex', gap:10,
      }}>
        {[{l:'Frame',v:'33 ms',c:'#22d3ee'},{l:'Inference',v:'4 ms',c:'#8b5cf6'},{l:'End-to-end',v:'<8 ms',c:'#34d399'}].map(s=>(
          <div key={s.l} style={{
            padding:'5px 14px', borderRadius:8,
            background:'rgba(0,0,0,.45)', backdropFilter:'blur(8px)',
            border:`1px solid ${s.c}30`,
            textAlign:'center',
          }}>
            <div style={{fontFamily:'monospace',fontSize:13,fontWeight:700,color:s.c}}>{s.v}</div>
            <div style={{fontSize:9,color:'rgba(255,255,255,.35)',marginTop:1}}>{s.l}</div>
          </div>
        ))}
      </div>
    </div>
  )
}

/* ═══════════════════════════════════════ SLIDE REGISTRY ══════════════*/
const SLIDES = [
  {id:'eye',     title:'Live Eye',        accent:'#22d3ee', Component:SlideLiveEye   },
  {id:'calib',   title:'Calibration',     accent:'#8b5cf6', Component:SlideCalibPlane},
  {id:'heatmap', title:'Gaze Heatmap',    accent:'#ff4fa3', Component:SlideHeatmap   },
  {id:'dwell',   title:'Dwell Click',     accent:'#a78bfa', Component:SlideDwellClick},
  {id:'target',  title:'Precision',       accent:'#34d399', Component:SlidePrecision },
  {id:'ai',      title:'AI Pipeline',     accent:'#ffb347', Component:SlideAIPipeline},
]

/* ═══════════════════════════════════════ MAIN SCREEN ════════════════*/
export default function Eyes() {
  const { phase, status } = useSystemStatus()
  const isLive   = phase === 'online'
  const isPaused = status?.engine === 'paused'

  const [activeProfile, setActiveProfile] = useState(0)
  const profiles = ['Work','Gaming','Present']
  const [snap,  setSnap]  = useState(true)
  const [debug, setDebug] = useState(false)

  const statusColor = isLive&&!isPaused?'var(--color-mint)':isPaused?'var(--color-amber)':'var(--color-danger)'
  const statusLabel = isLive&&!isPaused?'Control is live':isPaused?'Paused':'Engine offline'

  const [current, setCurrent] = useState(0)
  const [paused,  setPaused]  = useState(false)
  const timerRef = useRef(null)

  const goTo = useCallback(idx=>{
    setCurrent(((idx%SLIDES.length)+SLIDES.length)%SLIDES.length)
  },[])
  const next = useCallback(()=>goTo(current+1),[current,goTo])
  const prev = useCallback(()=>goTo(current-1),[current,goTo])

  useEffect(()=>{
    if(paused) return
    timerRef.current=setTimeout(next,SLIDE_MS)
    return ()=>clearTimeout(timerRef.current)
  },[current,paused,next])

  const slide = SLIDES[current]
  const {Component} = slide

  const acc={median:94,zones:[
    {label:'Top',    px:85,  color:'#22d3ee'},
    {label:'Middle', px:98,  color:'#34d399'},
    {label:'Bottom', px:115, color:'#ffb347'},
  ]}

  return (
    <div style={{
      height:'100%',display:'flex',flexDirection:'column',
      overflow:'hidden',paddingRight:40,paddingLeft:8,
      fontFamily:'var(--font-ui,"Sora",sans-serif)',
    }}>

      {/* ════ HEADER ════ */}
      <header style={{
        display:'grid',gridTemplateColumns:'1fr auto 1fr',
        alignItems:'center',height:68,flexShrink:0,paddingLeft:16,
      }}>
        <div style={{display:'flex',alignItems:'center',gap:10}}>
          <div style={{width:32,height:32,borderRadius:10,flexShrink:0,
            background:'linear-gradient(135deg,var(--color-violet),var(--color-cyan))'}}/>
          <span style={{fontSize:18,fontWeight:800,color:'#F4F0FF',letterSpacing:'-.02em'}}>GestureFlow</span>
        </div>
        <div style={{display:'flex',background:'rgba(255,255,255,.07)',
          border:'1px solid rgba(255,255,255,.10)',borderRadius:999,padding:4,gap:2}}>
          {profiles.map((p,i)=>(
            <button key={p} type="button" onClick={()=>setActiveProfile(i)} style={{
              padding:'7px 22px',borderRadius:999,fontSize:13,fontWeight:600,
              background:i===activeProfile?'linear-gradient(120deg,var(--color-violet),var(--color-pink))':'transparent',
              color:i===activeProfile?'#fff':'rgba(255,255,255,.5)',
              boxShadow:i===activeProfile?'0 2px 12px rgba(139,92,246,.4)':'none',
              transition:'all .3s cubic-bezier(.2,.8,.2,1)',
              cursor:'pointer',border:'none',fontFamily:'inherit',
            }}>{p}</button>
          ))}
        </div>
        <div style={{display:'flex',alignItems:'center',gap:12,justifyContent:'flex-end'}}>
          <div style={{display:'flex',alignItems:'center',gap:6}}>
            <span style={{width:7,height:7,borderRadius:'50%',background:statusColor,flexShrink:0}}/>
            <span style={{fontSize:13,fontWeight:600,color:'rgba(255,255,255,.7)'}}>{statusLabel}</span>
          </div>
          <button type="button" style={{
            display:'flex',alignItems:'center',gap:8,padding:'7px 18px',borderRadius:999,
            background:'linear-gradient(120deg,var(--color-violet),var(--color-pink) 60%,var(--color-amber))',
            color:'#fff',fontSize:13,fontWeight:700,boxShadow:'0 4px 16px rgba(139,92,246,.35)',
            border:'none',fontFamily:'inherit',cursor:'pointer',transition:'filter .2s',
          }}
          onMouseEnter={e=>e.currentTarget.style.filter='brightness(1.1)'}
          onMouseLeave={e=>e.currentTarget.style.filter='brightness(1)'}>
            Pause
            <kbd style={{fontSize:11,fontWeight:600,background:'rgba(255,255,255,.2)',
              borderRadius:6,padding:'2px 6px',border:'1px solid rgba(255,255,255,.15)'}}>Ctrl+Alt+G</kbd>
          </button>
        </div>
      </header>

      {/* ════ TITLE ════ */}
      <div style={{
        display:'flex',alignItems:'flex-end',justifyContent:'space-between',
        marginTop:4,marginBottom:16,paddingLeft:16,flexShrink:0,
      }}>
        <div>
          <h1 style={{margin:0,fontSize:'clamp(32px,3.5vw,46px)',fontWeight:800,
            letterSpacing:'-0.03em',color:'#F4F0FF',lineHeight:1.05}}>Eyes</h1>
          <p style={{margin:'6px 0 0',fontSize:14,color:'rgba(255,255,255,.45)'}}>
            Gaze tracking, calibration & system overview.
          </p>
        </div>
        <button type="button" style={{
          padding:'8px 20px',borderRadius:999,
          background:'linear-gradient(120deg,var(--color-cyan),var(--color-violet))',
          color:'#fff',fontSize:13,fontWeight:700,
          boxShadow:'0 4px 16px rgba(34,211,238,.3)',
          border:'none',fontFamily:'inherit',cursor:'pointer',
          transition:'filter .2s,transform .2s',
        }}
        onMouseEnter={e=>{e.currentTarget.style.filter='brightness(1.12)';e.currentTarget.style.transform='scale(1.04)'}}
        onMouseLeave={e=>{e.currentTarget.style.filter='brightness(1)';e.currentTarget.style.transform='scale(1)'}}>
          Recalibrate ↺
        </button>
      </div>

      {/* ════ BODY ════ */}
      <div style={{
        flex:1,display:'grid',
        gridTemplateColumns:'minmax(0,7fr) minmax(0,5fr)',
        columnGap:24,paddingLeft:16,paddingBottom:20,
        minHeight:0,alignItems:'stretch',
      }}>

        {/* ── LEFT: Carousel — NO background, content on main bg ── */}
        <div style={{display:'flex',flexDirection:'column',gap:12,minHeight:0}}>

          {/* Slide frame — transparent, just border + arrows */}
          <div
            onMouseEnter={()=>setPaused(true)}
            onMouseLeave={()=>setPaused(false)}
            style={{
              flex:1,minHeight:0,borderRadius:22,overflow:'hidden',
              /* NO background — content sits on aurora bg */
              border:'1px solid rgba(255,255,255,.09)',
              display:'flex',flexDirection:'column',position:'relative',
            }}
          >
            {/* Slide title badge */}
            <div style={{
              position:'absolute',top:14,left:14,zIndex:20,
              display:'flex',alignItems:'center',gap:7,
              padding:'5px 13px',borderRadius:999,
              background:'rgba(0,0,0,.35)',backdropFilter:'blur(10px)',
              border:`1px solid ${slide.accent}44`,
            }}>
              <div style={{width:7,height:7,borderRadius:'50%',background:slide.accent,
                boxShadow:`0 0 8px ${slide.accent}`,flexShrink:0}}/>
              <span style={{fontSize:12,fontWeight:700,color:slide.accent}}>{slide.title}</span>
            </div>

            {/* Arrows */}
            {[{fn:prev,side:'left',Icon:ChevronLeft},{fn:next,side:'right',Icon:ChevronRight}].map(({fn,side,Icon})=>(
              <button key={side} onClick={fn} style={{
                position:'absolute',[side]:10,top:'50%',transform:'translateY(-50%)',
                zIndex:20,width:30,height:30,borderRadius:'50%',
                background:'rgba(0,0,0,.4)',backdropFilter:'blur(8px)',
                border:'1px solid rgba(255,255,255,.13)',
                color:'rgba(255,255,255,.6)',cursor:'pointer',
                display:'flex',alignItems:'center',justifyContent:'center',
                transition:'all .2s',
              }}
              onMouseEnter={e=>{e.currentTarget.style.background='rgba(0,0,0,.65)';e.currentTarget.style.color='#fff'}}
              onMouseLeave={e=>{e.currentTarget.style.background='rgba(0,0,0,.4)';e.currentTarget.style.color='rgba(255,255,255,.6)'}}>
                <Icon size={15}/>
              </button>
            ))}

            {/* Slide content */}
            <div style={{flex:1,display:'flex',flexDirection:'column',minHeight:0,paddingBottom:44}}>
              <Component key={current} active={true}/>
            </div>

            {/* Dot indicators */}
            <div style={{
              position:'absolute',bottom:0,left:0,right:0,
              padding:'8px 16px 12px',
              display:'flex',alignItems:'center',justifyContent:'center',gap:7,
            }}>
              {SLIDES.map((s,i)=>(
                <button key={s.id} onClick={()=>goTo(i)} style={{
                  borderRadius:999,border:'none',cursor:'pointer',padding:0,
                  width:i===current?22:8,height:8,
                  background:i===current?slide.accent:'rgba(255,255,255,.2)',
                  boxShadow:i===current?`0 0 8px ${slide.accent}88`:'none',
                  transition:'all .4s cubic-bezier(.2,.8,.2,1)',
                }}/>
              ))}
            </div>

            {/* Countdown bar */}
            {!paused&&(
              <div style={{position:'absolute',bottom:0,left:0,right:0,height:2,
                background:'rgba(255,255,255,.06)'}}>
                <div key={current} style={{
                  height:'100%',background:slide.accent,opacity:.6,
                  animation:`slide-progress ${SLIDE_MS}ms linear forwards`,
                }}/>
              </div>
            )}
          </div>

          {/* Thumbnail strip */}
          <div style={{display:'flex',gap:8,flexShrink:0}}>
            {SLIDES.map((s,i)=>(
              <button key={s.id} onClick={()=>goTo(i)} style={{
                flex:1,padding:'7px 4px',borderRadius:12,
                background:i===current?`${s.accent}14`:'rgba(255,255,255,.03)',
                border:`1px solid ${i===current?s.accent+'3a':'rgba(255,255,255,.06)'}`,
                cursor:'pointer',transition:'all .25s',
                display:'flex',flexDirection:'column',alignItems:'center',gap:3,
              }}>
                <div style={{width:6,height:6,borderRadius:'50%',
                  background:i===current?s.accent:'rgba(255,255,255,.18)',
                  boxShadow:i===current?`0 0 6px ${s.accent}`:'none',transition:'all .25s'}}/>
                <span style={{fontSize:9,fontWeight:700,
                  color:i===current?s.accent:'rgba(255,255,255,.28)',
                  textAlign:'center',lineHeight:1.2,transition:'color .25s'}}>
                  {s.title}
                </span>
              </button>
            ))}
          </div>
        </div>

        {/* ── RIGHT: Accuracy + Settings ── */}
        <div style={{display:'flex',flexDirection:'column',gap:16,minHeight:0}}>

          {/* Accuracy */}
          <div style={{
            borderRadius:20,padding:'18px 20px',flexShrink:0,
            background:'rgba(255,255,255,.05)',
            backdropFilter:'blur(24px)',WebkitBackdropFilter:'blur(24px)',
            boxShadow:'inset 0 1px 0 rgba(255,255,255,.14),inset 0 0 0 1px rgba(255,255,255,.07)',
          }}>
            <div style={{fontSize:11,fontWeight:700,letterSpacing:'.14em',
              textTransform:'uppercase',color:'rgba(255,255,255,.4)',marginBottom:12}}>
              ACCURACY
            </div>
            <div style={{display:'flex',alignItems:'center',gap:14,marginBottom:14}}>
              <svg viewBox="0 0 90 90" width={78} height={78} style={{flexShrink:0}}>
                <defs>
                  <linearGradient id="aeg" x1="0%" y1="0%" x2="100%" y2="100%">
                    <stop offset="0%" stopColor="#22d3ee"/>
                    <stop offset="100%" stopColor="#34d399"/>
                  </linearGradient>
                </defs>
                {(()=>{const r=32,c=2*Math.PI*r,sw=c*.75;return(<>
                  <circle cx={45} cy={45} r={r} fill="none" stroke="rgba(255,255,255,.08)"
                    strokeWidth={8} strokeDasharray={`${sw} ${c}`}
                    strokeLinecap="round" transform="rotate(135 45 45)"/>
                  <circle cx={45} cy={45} r={r} fill="none" stroke="url(#aeg)"
                    strokeWidth={8} strokeDasharray={`${sw*(acc.median/100)} ${c}`}
                    strokeLinecap="round" transform="rotate(135 45 45)"
                    style={{filter:'drop-shadow(0 0 5px rgba(34,211,238,.6))'}}/>
                  <text x={45} y={42} textAnchor="middle" fill="#F4F0FF"
                    fontSize={16} fontWeight={800} fontFamily="monospace">{acc.median}</text>
                  <text x={45} y={54} textAnchor="middle"
                    fill="rgba(255,255,255,.4)" fontSize={8} fontWeight={600}>px error</text>
                </>)})()}
              </svg>
              <div>
                <div style={{fontSize:18,fontWeight:800,color:'#34d399'}}>Excellent</div>
                <div style={{fontSize:11,color:'rgba(255,255,255,.45)',marginTop:4,lineHeight:1.5}}>
                  Calibrated today<br/>9 reference points
                </div>
              </div>
            </div>
            {acc.zones.map(z=>(
              <div key={z.label} style={{marginBottom:8}}>
                <div style={{display:'flex',justifyContent:'space-between',marginBottom:4}}>
                  <span style={{fontSize:11,color:'rgba(255,255,255,.5)',fontWeight:600}}>{z.label}</span>
                  <span style={{fontFamily:'monospace',fontSize:11,fontWeight:700,color:z.color}}>{z.px}px</span>
                </div>
                <div style={{height:5,borderRadius:999,background:'rgba(255,255,255,.08)',overflow:'hidden'}}>
                  <div style={{height:'100%',borderRadius:999,background:z.color,
                    width:`${(z.px/130)*100}%`,boxShadow:`0 0 6px ${z.color}88`}}/>
                </div>
              </div>
            ))}
          </div>

          {/* Settings */}
          <div style={{
            borderRadius:20,padding:'16px 20px',flexShrink:0,
            background:'rgba(255,255,255,.05)',
            backdropFilter:'blur(24px)',WebkitBackdropFilter:'blur(24px)',
            boxShadow:'inset 0 1px 0 rgba(255,255,255,.14),inset 0 0 0 1px rgba(255,255,255,.07)',
          }}>
            <div style={{fontSize:14,fontWeight:700,color:'#F4F0FF',marginBottom:12}}>Settings</div>
            <div style={{display:'flex',alignItems:'center',justifyContent:'space-between',marginBottom:10}}>
              <div>
                <div style={{fontSize:13,fontWeight:600,color:'#F4F0FF'}}>Snap to targets</div>
                <div style={{fontSize:11,color:'rgba(255,255,255,.4)',marginTop:2}}>Lands on nearest button</div>
              </div>
              <Toggle checked={snap} onChange={setSnap} variant="eyes" label="Snap to targets"/>
            </div>
            <div style={{height:1,background:'rgba(255,255,255,.07)',margin:'0 0 10px'}}/>
            <div style={{display:'flex',alignItems:'center',justifyContent:'space-between'}}>
              <div>
                <div style={{fontSize:13,fontWeight:600,color:'#F4F0FF'}}>Debug overlay</div>
                <div style={{fontSize:11,color:'rgba(255,255,255,.4)',marginTop:2}}>Gaze dot and dwell ring</div>
              </div>
              <Toggle checked={debug} onChange={setDebug} variant="eyes" label="Debug overlay"/>
            </div>
          </div>

          <div style={{flex:1}}/>

          {/* Recalibrate */}
          <button type="button" style={{
            width:'100%',padding:'13px 0',borderRadius:16,
            background:'linear-gradient(120deg,var(--color-cyan),var(--color-violet))',
            color:'#fff',fontSize:14,fontWeight:700,
            boxShadow:'0 4px 20px rgba(34,211,238,.3)',
            border:'none',fontFamily:'inherit',cursor:'pointer',flexShrink:0,
            transition:'filter .2s,transform .2s',
          }}
          onMouseEnter={e=>{e.currentTarget.style.filter='brightness(1.12)';e.currentTarget.style.transform='translateY(-2px)'}}
          onMouseLeave={e=>{e.currentTarget.style.filter='brightness(1)';e.currentTarget.style.transform='translateY(0)'}}>
            Recalibrate ↺
          </button>
        </div>
      </div>
    </div>
  )
}
