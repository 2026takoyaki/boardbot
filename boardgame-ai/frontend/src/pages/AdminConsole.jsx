import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useWebSocket } from '../hooks/useWebSocket'
import { audio as audioApi, useAudioPlayer } from '../hooks/useAudioPlayer'
import GameTopBar from '../components/common/GameTopBar'

/**
 * 관리자 콘솔 — 발표용 연출 버튼.
 *
 * 발표에서 시스템을 보여주려면 그 순간까지 게임을 굴려야 한다. 늑대인간 밤을
 * 보여주려면 사람을 앉히고 카드를 돌리고 역할 안내를 지나야 하는데, 발표
 * 시간에 그럴 자리가 없다. 여기서는 **그 순간만** 버튼 하나로 재현한다.
 *
 * 버튼 하나에 조명·목소리·효과음이 함께 나간다. 무엇이 나가는지는 백엔드가
 * 정한다(backend/show_acts.py) — 목록을 화면이 갖고 있으면 연출을 하나 더할
 * 때 두 곳을 고쳐야 하고, 한쪽만 고치면 눌러도 아무 일이 없는 버튼이 생긴다.
 *
 * 컨트롤 세션과 같은 소켓을 쓴다. 나갈 때 조명을 되돌리는 일은 백엔드가 한다.
 *
 * ## 프로그램
 *
 * 위쪽 큰 버튼은 연출 여러 개를 한 호흡으로 잇는다(backend/show_acts.py의
 * ShowProgram). 하나씩 누르면 누르는 사이가 비고, 관객 눈에는 발표자가
 * 효과음을 트는 것으로 보인다. 프로그램은 그 사이를 배경음으로 채우고,
 * 순서와 박자를 백엔드가 쥔다. 아래 작은 버튼들은 그 재료이자 비상용이다.
 */

// 연출이 도는 동안 버튼을 잠근다. 다시 누르면 조명이 중간에 처음부터 다시
// 시작해서, 정작 보여주려던 장면이 발표장에서 깨진다.
//
// 잠금을 푸는 것은 **목소리가 끝났을 때**다. 시간을 재서 풀지 않는 이유는
// 백엔드가 연출의 끝을 정확히 모르기 때문이다(효과음 길이를 몰라서 — 아래
// playOverlappingSfx 참고). 재생기가 끝을 알려주므로 그걸 쓴다.
//
// 아래는 안전망일 뿐이다. 목소리가 아예 안 나오는 경우(음원 없음)에도 버튼이
// 영영 잠기지 않게 한다.
const LOCK_FAILSAFE_MS = 15000


export default function AdminConsole({ onExit }) {
  const [acts, setActs] = useState([])
  const [programs, setPrograms] = useState([])
  const [running, setRunning] = useState(null)
  // 프로그램이 지금 어느 연출을 돌고 있는가. 카드에 그 대사를 띄운다.
  const [progAct, setProgAct] = useState(null)
  // 소등 스위치. 켜면 방이 꺼지고 연출 버튼이 전부 잠긴다.
  //
  // 잠그는 이유: 연출은 저마다 방을 특정 색으로 몰고 간다. 소등한 채로 눌리면
  // 방이 곧바로 밝아져서, 스위치는 켜져 있는데 방은 켜져 있는 상태가 된다.
  // 화면과 방이 어긋나는 것이 이 콘솔에서 제일 나쁘다.
  const [blackout, setBlackout] = useState(false)

  // 지금 도는 연출의 겹침 값. 효과음 메시지에는 어느 연출인지 안 적혀 있어서
  // (연출은 한 번에 하나만 도므로) 누를 때 여기 적어 둔다.
  const overlapRef = useRef(0)
  // 프로그램에서는 효과음이 여러 번 온다. 연출 순서대로 겹침 값을 줄 세워 두고
  // 효과음이 올 때마다 하나씩 꺼낸다. 메시지에는 어느 연출인지 안 적혀 있지만
  // 순서는 백엔드가 지키므로(연출 하나씩, 효과음 → 목소리) 세는 것으로 충분하다.
  const overlapQueueRef = useRef([])
  const sfxRef = useRef(null)
  const sendRef = useRef(null)

  /**
   * 효과음은 공용 재생기를 거치지 않고 여기서 직접 튼다.
   *
   * 공용 재생기는 Audio 하나를 돌려쓰며 한 번에 하나만 재생하고, 다음 항목은
   * 재생 완료 통보(ack)를 받아야 나간다. 그래서 그 길로는 효과음과 목소리가
   * 절대 겹칠 수 없다 — 늑대 울음이 완전히 잦아든 뒤에야 진행자가 입을 연다.
   *
   * 대신 여기서 따로 틀고, **끝나기 조금 전에 완료 통보를 보내** 목소리를
   * 일찍 끌어온다. 울음 끝물에 말이 얹혀 한 덩어리로 들린다. 순서와 내용의
   * 주인은 여전히 백엔드다(backend/control_session.py).
   */
  const playOverlappingSfx = useCallback((url, playbackId) => {
    sfxRef.current?.stop()
    const overlap = overlapQueueRef.current.length
      ? overlapQueueRef.current.shift()
      : overlapRef.current
    let acked = false
    let timer = 0
    const ack = () => {
      if (acked) return
      acked = true
      window.clearTimeout(timer)
      sendRef.current?.('audio_ack', { playback_id: playbackId, status: 'played' })
    }
    const el = new Audio(url)
    el.volume = audioApi.volumes().sfx
    // 길이를 알아야 언제 통보할지 정할 수 있다. 파일이 없거나(등록만 해 둔
    // 효과음) 못 읽으면 곧바로 통보해서 목소리가 막히지 않게 한다.
    el.addEventListener('loadedmetadata', () => {
      const ms = Number.isFinite(el.duration) ? el.duration * 1000 : 0
      timer = window.setTimeout(ack, Math.max(0, ms - overlap))
    })
    el.addEventListener('ended', ack)
    el.addEventListener('error', ack)
    el.play().catch(ack)
    sfxRef.current = { stop: () => { try { el.pause() } catch { /* 이미 끝남 */ } ack() } }
  }, [])

  // 연출 음원을 미리 받아 둔다. 누를 때 받으면 조명은 바로 바뀌는데 소리는
  // 다운로드·디코딩만큼 늦게 난다(핫스팟에서 수백 ms). 받아 둔 건 메모리의
  // blob 주소로 바꿔 틀어서 네트워크를 아예 안 탄다.
  const blobUrlsRef = useRef(new Map())
  useEffect(() => {
    const urls = new Set()
    acts.forEach((a) => {
      if (a.voice_url) urls.add(a.voice_url)
      if (a.sfx_url) urls.add(a.sfx_url)
    })
    urls.forEach((u) => {
      if (blobUrlsRef.current.has(u)) return
      fetch(u)
        .then((r) => (r.ok ? r.blob() : null))
        .then((b) => { if (b) blobUrlsRef.current.set(u, URL.createObjectURL(b)) })
        .catch(() => { /* 못 받으면 원래 주소로 튼다 */ })
    })
  }, [acts])

  const onAudioMessage = useCallback((raw) => {
    let msg = raw
    const src = raw.payload?.audio_url
    const local = src && blobUrlsRef.current.get(src)
    if (local) msg = { ...raw, payload: { ...raw.payload, audio_url: local } }
    if (msg.msg_type === 'sfx_play') {
      const { audio_url, playback_id } = msg.payload || {}
      if (audio_url && playback_id) {
        playOverlappingSfx(audio_url, playback_id)
        return
      }
    }
    audioApi.enqueue(msg)
  }, [playOverlappingSfx])

  // 프로그램 진행 통보. 사건이라 cue로 온다 — 메시지 목록에서 읽으면 한 틱에
  // 두 개가 겹쳤을 때 앞의 것을 놓친다(끝 통보를 놓치면 버튼이 안 풀린다).
  const progLockRef = useRef(0)
  const onCue = useCallback((payload) => {
    if (payload?.cue !== 'show_program') return
    if (payload.state === 'act') {
      setProgAct(payload.act)
    } else if (payload.state === 'done' || payload.state === 'stopped') {
      window.clearTimeout(progLockRef.current)
      overlapQueueRef.current = []
      setProgAct(null)
      setRunning((cur) => (cur && cur.startsWith('prog:') ? null : cur))
    }
  }, [])

  const { send, connected, messages } = useWebSocket('/ws/control', { onAudioMessage, onCue })
  useAudioPlayer(send)
  useEffect(() => { sendRef.current = send }, [send])
  useEffect(() => () => sfxRef.current?.stop(), [])

  const hello = useMemo(
    () => messages.find((m) => m.msg_type === 'hello')?.payload,
    [messages],
  )
  useEffect(() => {
    if (hello?.acts) setActs(hello.acts)
    if (hello?.programs) setPrograms(hello.programs)
  }, [hello])

  // 들어오면 로비 배경음을 끈다. 여기서는 음악도 연출의 일부라 프로그램이
  // 직접 틀고 끊는다 — 로비 음악이 깔려 있으면 "음악이 끊기는 순간"이 안 생긴다.
  useEffect(() => { audioApi.stopBgm() }, [])

  // 배경음 음량이 0이면 프로그램의 음악이 통째로 안 들린다. 발표장에서 처음
  // 알면 늦으므로 여기 띄워 둔다.
  const [bgmMuted, setBgmMuted] = useState(() => audioApi.volumes().bgm <= 0)
  useEffect(() => audioApi.onVolumeChange?.(() => setBgmMuted(audioApi.volumes().bgm <= 0)), [])

  // 실물 전구가 몇 개 붙어 있는가. 들어오자마자 한 번 묻고, 버튼으로 다시 묻는다.
  //
  // 서버는 조명이 죽어도 멀쩡히 돈다(조명이 게임을 막지 않도록). 그래서 이게
  // 없으면 연출을 눌러 보기 전까지 조명이 죽은 줄 모른다 — 예선이 그랬다.
  // 다시 찾기는 IP가 바뀌었어도 핫스팟을 훑어 찾아 붙인다(bulb/discovery.py).
  //
  // 따로 들고 있는 이유: 메시지 목록은 최근 20개만 남는다(최신이 앞). 연출을
  // 몇 번 누르면 오디오 메시지에 밀려 상태가 목록에서 사라진다.
  const [lightStatus, setLightStatus] = useState(null)
  useEffect(() => {
    const latest = messages[0]
    if (latest?.msg_type === 'light_status') setLightStatus(latest.payload)
  }, [messages])
  const [probing, setProbing] = useState(false)
  const probe = useCallback(() => {
    setProbing(true)
    send('CONTROL_LIGHT_PROBE', {})
  }, [send])
  useEffect(() => { setProbing(false) }, [lightStatus])
  const probedRef = useRef(false)
  useEffect(() => {
    if (!connected || probedRef.current) return
    probedRef.current = true
    probe()
  }, [connected, probe])

  // 바탕 조명의 색·밝기·페이드는 전부 백엔드가 갖는다(bulb/scenes.py). 여기서
  // 숫자를 들고 슬라이더 경로로 보내면 색온도가 빠져 전구마다 흰색이 갈린다.
  const setRoom = useCallback((dark) => send('CONTROL_SHOW_REST', { dark }), [send])
  const restLight = useCallback(() => setRoom(false), [setRoom])

  const toggleBlackout = () => {
    const next = !blackout
    setBlackout(next)
    setRoom(next)
  }

  /**
   * 들어오면 방을 바탕으로 맞춘다.
   *
   * 로비와 같은 백색이라 들어오는 순간에는 아무 일도 일어나지 않는다. 그게
   * 목적이다 — 관리자 화면에 들어갔다는 이유로 무대가 먼저 바뀌면 안 된다.
   * 그래도 한 번 맞추는 이유는, 직전 연출이 방을 다른 색으로 두고 나갔을 수
   * 있어서다. 어디서 들어오든 같은 자리에서 시작해야 한다.
   */
  const primedRef = useRef(false)
  useEffect(() => {
    if (!connected || primedRef.current) return
    primedRef.current = true
    restLight()
  }, [connected, restLight])

  const lockRef = useRef(0)
  const unlockRef = useRef(null)
  useEffect(() => () => {
    window.clearTimeout(lockRef.current)
    unlockRef.current?.()
  }, [])

  const fireProgram = (prog) => {
    if (running || blackout) return
    overlapQueueRef.current = prog.acts.filter((a) => a.has_sfx).map((a) => a.voice_overlap_ms ?? 0)
    send('CONTROL_PROGRAM', { program: prog.id })
    setRunning(`prog:${prog.id}`)
    setProgAct(null)
    // 안전망. 끝 통보는 백엔드가 보내지만, 연결이 끊기면 영영 안 온다.
    window.clearTimeout(progLockRef.current)
    progLockRef.current = window.setTimeout(() => {
      setRunning(null)
      setProgAct(null)
    }, (prog.duration_ms || 20000) + 2 * LOCK_FAILSAFE_MS)
  }

  // 정지. 남은 걸음을 버리고 음악을 끄고 방을 바탕으로 돌린다. 지금 나가는
  // 목소리 한 줄은 끝까지 간다(백엔드 _stop_everything 참고).
  const stopAll = () => {
    send('CONTROL_STOP', {})
    sfxRef.current?.stop()
    audioApi.stopBgm()
    overlapQueueRef.current = []
    window.clearTimeout(lockRef.current)
    window.clearTimeout(progLockRef.current)
    unlockRef.current?.()
    unlockRef.current = null
    setRunning(null)
    setProgAct(null)
  }
  useEffect(() => () => window.clearTimeout(progLockRef.current), [])

  const fire = (act) => {
    if (running || blackout) return
    overlapQueueRef.current = []
    overlapRef.current = act.voice_overlap_ms ?? 0
    send('CONTROL_SHOW', { act: act.id })
    setRunning(act.id)

    // 말이 끝나고 **조명도 끝나면** 푼다. 소리가 꺼져 있으면(진행자 음량 0)
    // 재생기가 건너뛰면서 같은 신호를 보내므로, 그 경우에도 버튼은 제때 풀린다.
    //
    // 조명을 기다리는 이유: 피날레처럼 무지개가 말보다 훨씬 긴 연출이 있다.
    // 말이 끝났다고 풀어 두면 무지개가 도는 도중에 다음 버튼이 눌려 끊긴다.
    const lightDoneAt = performance.now() + (act.light_ms || 0)
    unlockRef.current?.()
    unlockRef.current = audioApi.onNextTtsEnded(() => {
      unlockRef.current = null
      const wait = Math.max(0, lightDoneAt - performance.now())
      window.clearTimeout(lockRef.current)
      lockRef.current = window.setTimeout(() => setRunning(null), wait)
    })
    window.clearTimeout(lockRef.current)
    lockRef.current = window.setTimeout(() => {
      unlockRef.current?.()
      unlockRef.current = null
      setRunning(null)
    }, (act.duration_ms || 4000) + LOCK_FAILSAFE_MS)
  }

  return (
    // data-noclick: 이 화면에서는 공용 버튼 클릭음이 울리지 않는다(App.jsx).
    // 발표 중에 누르는 자리라, 클릭음이 그때마다 연출 소리 앞에 끼어든다.
    // 연출의 효과음은 그대로 나간다 — 막는 것은 UI 소리뿐이다.
    <div className="ac-root" data-noclick>
      <GameTopBar
        theme="werewolf"
        title="발표 연출"
        send={send}
        connected={connected}
        onExit={onExit}
        showStrategy={false}
      />

      <div className="ac-body">
        {/* 제목은 상단바가 이미 달고 있다. 여기서 한 번 더 쓰면 같은 말이
            두 줄 차지하고, 그만큼 버튼이 작아진다. */}
        {/* 프로그램 — 발표에서 실제로 누르는 버튼. 카드 위쪽이 누르기 전에 할
            말(대본)이고, 아래가 그 뒤에 보드봇이 하는 말이다. */}
        <div className="ac-progs">
          {programs.map((p) => {
            const on = running === `prog:${p.id}`
            return (
              <button
                key={p.id}
                type="button"
                className={`ac-prog${on ? ' running' : ''}`}
                onClick={() => fireProgram(p)}
                disabled={Boolean(running) || !connected || blackout}
              >
                <div className="ac-prog-hd">
                  <span className="ac-prog-label">{p.label}</span>
                  <span className="ac-act-dur">
                    {on ? '진행 중' : `약 ${Math.round(p.duration_ms / 1000)}초`}
                  </span>
                </div>
                <p className="ac-prog-setup"><b>먼저 말하기</b>{p.setup}</p>
                <ol className="ac-prog-lines">
                  {p.acts.map((a) => (
                    <li key={a.id} className={on && progAct === a.id ? 'now' : ''}>
                      <span className="ac-act-persona">{a.persona}</span>
                      <span className="ac-prog-line">“{a.text}”</span>
                      {a.has_voice === false && <span className="ac-prog-warn">음원 없음</span>}
                    </li>
                  ))}
                </ol>
                <span className="ac-act-hint">{p.hint}</span>
              </button>
            )
          })}
        </div>

        <p className="ac-sub">
          개별 연출 — 조명·목소리·효과음이 함께 나갑니다. ‘발표용’ 표시가 없는 것은 실제 게임 연출 그대로입니다.
        </p>

        <div className="ac-grid">
          {acts.length === 0 && (
            <div className="ac-empty">
              {connected ? '연출 목록을 받는 중…' : '서버에 연결하는 중…'}
            </div>
          )}
          {acts.map((a) => (
            <button
              key={a.id}
              type="button"
              className={`ac-act${running === a.id ? ' running' : ''}`}
              title={`${a.text}\n${a.hint}`}
              onClick={() => fire(a)}
              disabled={Boolean(running) || !connected || blackout}
            >
              <div className="ac-act-hd">
                <span className="ac-act-label">{a.label}</span>
                <span className="ac-act-persona">{a.persona}</span>
              </div>
              <p className="ac-act-text">“{a.text}”</p>
              <div className="ac-act-ft">
                <span className="ac-act-hint">{a.hint}</span>
                <span className="ac-act-dur">
                  {running === a.id ? '재생 중' : `${(a.duration_ms / 1000).toFixed(1)}초`}
                </span>
              </div>
              {/* 음원이 없으면 조명과 자막만 나간다. 발표장에서 처음 알게 되면
                  늦으므로 누르기 전에 보이게 둔다. */}
              {a.has_voice === false && <span className="ac-act-warn">음원 없음</span>}
            </button>
          ))}
        </div>

        <div className="ac-foot">
          {/* 정지는 언제나 눌린다. 다른 버튼이 전부 잠긴 동안 쓰는 것이라서다. */}
          <button type="button" className="ac-stop" onClick={stopAll} disabled={!connected}>
            ■ 정지
          </button>
          {bgmMuted && <span className="ac-bgm-warn">배경음 음량 0 — 음악이 안 나옵니다</span>}

          {/* 소등은 눌러서 켜고 끄는 **상태**다. 한 번 누르면 끝나는 동작으로
              보이면 안 된다 — 지금 잠겨 있다는 것이 버튼에 남아 있어야 위의
              연출들이 왜 안 눌리는지 알 수 있다. */}
          <button
            type="button"
            className={`ac-toggle${blackout ? ' on' : ''}`}
            onClick={toggleBlackout}
            disabled={!connected}
            aria-pressed={blackout}
          >
            <span className="ac-toggle-sw" aria-hidden><span className="ac-toggle-knob" /></span>
            소등
          </button>

          {/* 연출은 스스로 바탕으로 돌아온다. 그래도 되돌릴 자리를 두는 이유는
              연결이 끊기거나 소리가 꺼져 있어 끝 신호를 못 받는 경우다. */}
          <button
            type="button"
            className="ac-reset"
            onClick={restLight}
            disabled={!connected || blackout}
          >
            조명 원래대로
          </button>

          <span className="ac-foot-note">
            {blackout
              ? '소등 중입니다. 연출을 쓰려면 소등을 끄세요.'
              : '연출이 끝나면 조명이 알아서 돌아옵니다. 나가면 로비 조명으로 복귀합니다.'}
          </span>

          <LightStatus status={lightStatus} probing={probing} onProbe={probe} disabled={!connected} />
        </div>
      </div>

      <style>{CSS}</style>
    </div>
  )
}

/**
 * 전구 연결 상태. 발표 직전에 이것만 보고 판단할 수 있어야 한다.
 *
 *   초록  전구가 기대한 수만큼 붙어 있다
 *   주황  일부만 붙어 있다 — 한쪽 전구 전원·핫스팟 확인
 *   빨강  하나도 없다
 *   회색  실물 전구 모드가 아니다(LIGHT_DRIVER) — 화면 조명만 움직인다
 */
function LightStatus({ status, probing, onProbe, disabled }) {
  let tone = 'idle'
  let text = '전구 확인 중…'
  if (status && !probing) {
    const n = status.active?.length ?? 0
    if (status.driver !== 'yeelight') {
      tone = 'idle'
      text = `실물 전구 꺼짐 (${status.driver})`
    } else if (status.ok) {
      tone = 'ok'
      text = `전구 ${n}/${status.expected} 연결`
    } else if (n > 0) {
      tone = 'warn'
      text = `전구 ${n}/${status.expected}만 연결`
    } else {
      tone = 'bad'
      text = '전구 연결 안 됨'
    }
  }
  const title = status?.active?.length ? status.active.join(', ') : undefined
  return (
    <div className={`ac-light ac-light-${tone}`} title={title}>
      <span className="ac-light-dot" aria-hidden />
      <span className="ac-light-text">{text}</span>
      <button type="button" className="ac-light-btn" onClick={onProbe} disabled={disabled || probing}>
        {probing ? '찾는 중' : '다시 찾기'}
      </button>
    </div>
  )
}

const CSS = `
  /* 화면에 고정한다. 발표 중에 스크롤해서 버튼을 찾는 일이 있으면 안 된다. */
  .ac-root {
    position: absolute; inset: 0;
    background: var(--bg);
    color: var(--fg);
    overflow: hidden;
    display: flex; flex-direction: column;
  }
  .ac-body {
    flex: 1; min-height: 0;
    display: flex; flex-direction: column;
    gap: 16px;
    padding: 66px 32px 22px;
  }

  .ac-sub { margin: 0; flex-shrink: 0; font-size: 13px; color: var(--fg-mute); }

  /* 프로그램 — 화면의 주인공. 발표에서 누르는 것은 이 셋이다. */
  .ac-progs {
    flex: 1; min-height: 0;
    display: grid;
    grid-template-columns: repeat(4, 1fr);
    gap: 12px;
  }
  .ac-prog {
    appearance: none;
    display: flex; flex-direction: column; gap: 12px;
    padding: 20px 22px;
    min-width: 0; min-height: 0;
    text-align: left;
    border: 2px solid color-mix(in oklch, var(--accent) 45%, var(--border));
    border-radius: var(--radius-xl);
    background: color-mix(in oklch, var(--accent) 7%, var(--bg-surface));
    color: var(--fg);
    font-family: inherit;
    cursor: pointer;
    overflow: hidden;
    transition: border-color 130ms ease, background 130ms ease, transform 130ms ease;
  }
  .ac-prog:hover:not(:disabled) { border-color: var(--accent); transform: translateY(-2px); }
  .ac-prog:disabled { opacity: 0.42; cursor: not-allowed; }
  .ac-prog:focus-visible { outline: 2px solid var(--accent); outline-offset: 3px; }
  .ac-prog.running {
    opacity: 1;
    border-color: var(--accent);
    background: color-mix(in oklch, var(--accent) 18%, var(--bg-surface));
  }
  .ac-prog-hd { display: flex; align-items: baseline; justify-content: space-between; gap: 10px; }
  .ac-prog-label { font-size: 23px; font-weight: 800; letter-spacing: -0.025em; white-space: nowrap; }
  .ac-prog-setup {
    margin: 0;
    font-size: clamp(14px, 1.15vw, 16.5px); line-height: 1.55;
    color: var(--fg-soft);
    text-wrap: pretty;
  }
  .ac-prog-setup b {
    display: block;
    margin-bottom: 3px;
    font-size: 11.5px; font-weight: 750; letter-spacing: 0.06em;
    color: var(--fg-mute);
  }
  .ac-prog-lines {
    flex: 1; min-height: 0;
    margin: 0; padding: 0;
    list-style: none;
    display: flex; flex-direction: column; justify-content: center; gap: 9px;
    overflow: hidden;
  }
  .ac-prog-lines li {
    display: flex; align-items: baseline; gap: 9px;
    padding: 6px 10px;
    border-radius: var(--radius-sm);
    font-size: clamp(13.5px, 1.1vw, 15.5px); line-height: 1.5;
  }
  .ac-prog-lines li.now {
    background: color-mix(in oklch, var(--accent) 26%, transparent);
    font-weight: 650;
  }
  .ac-prog-line { min-width: 0; }
  .ac-prog-warn { font-size: 11px; font-weight: 700; color: var(--warn); white-space: nowrap; }

  .ac-stop {
    appearance: none;
    padding: 11px 18px;
    border-radius: var(--radius-sm);
    border: 1px solid color-mix(in oklch, #ff5a5a 55%, var(--border));
    background: color-mix(in oklch, #ff5a5a 12%, var(--bg-elev));
    color: var(--fg);
    font-family: inherit; font-size: 14px; font-weight: 750;
    cursor: pointer; white-space: nowrap;
  }
  .ac-stop:hover:not(:disabled) { background: color-mix(in oklch, #ff5a5a 24%, var(--bg-elev)); }
  .ac-stop:disabled { opacity: 0.5; cursor: not-allowed; }
  .ac-bgm-warn {
    font-size: 12.5px; font-weight: 700;
    padding: 5px 10px; border-radius: 999px;
    background: color-mix(in oklch, var(--warn) 16%, transparent);
    color: var(--warn);
    white-space: nowrap;
  }

  /* 전부 한 화면에 보여야 한다. 발표자가 다음 버튼을 눈으로 찾는 시간이
     그대로 발표의 빈 자리가 된다. */
  /* 개별 연출은 재료이자 비상용이다. 이름만 보이면 된다 — 대사는 위 프로그램
     카드에 있고, 여기까지 다 적으면 정작 눌러야 할 버튼이 작아진다. */
  .ac-grid {
    flex-shrink: 0;
    display: grid;
    grid-template-columns: repeat(7, 1fr);
    gap: 8px;
  }
  .ac-act-text, .ac-act-hint { display: none !important; }
  /* 홀수 번째로 마지막에 남는 카드는 한 줄을 다 쓴다. 반쪽만 채우고 옆을
     비워두면 자리가 빠진 것처럼 보인다. 지금은 전략 조언이 그 자리인데,
     대사가 제일 길어서 넓은 카드가 마침 맞다. */

  .ac-act {
    position: relative;
    appearance: none;
    display: flex; flex-direction: column;
    gap: 4px;
    padding: 9px 11px;
    min-width: 0; min-height: 0;
    text-align: left;
    border: 1px solid var(--border);
    border-radius: var(--radius-xl);
    background: var(--bg-surface);
    color: var(--fg);
    font-family: inherit;
    cursor: pointer;
    transition: border-color 130ms ease, background 130ms ease, transform 130ms ease;
  }
  .ac-act:hover:not(:disabled) {
    border-color: var(--accent);
    background: var(--bg-elev);
    transform: translateY(-2px);
  }
  .ac-act:active:not(:disabled) { transform: translateY(0); }
  .ac-act:disabled { opacity: 0.42; cursor: not-allowed; }
  .ac-act:focus-visible { outline: 2px solid var(--accent); outline-offset: 3px; }
  .ac-act.running {
    opacity: 1;
    border-color: var(--accent);
    background: color-mix(in oklch, var(--accent) 14%, var(--bg-surface));
  }

  .ac-act-hd { display: flex; align-items: baseline; gap: 10px; flex-wrap: wrap; }
  .ac-act-label { font-size: 13.5px; font-weight: 750; letter-spacing: -0.02em; white-space: nowrap; }
  .ac-act-persona {
    font-size: 12px; font-weight: 700;
    padding: 3px 9px;
    border-radius: 999px;
    background: color-mix(in oklch, var(--accent) 15%, var(--bg-elev));
    color: color-mix(in oklch, var(--accent) 72%, var(--fg));
    white-space: nowrap;
  }

  /* 무엇이 나갈지 누르기 전에 읽혀야 한다. 발표자는 이 문장에 맞춰 다음 말을
     준비하므로, 자막이 아니라 대본에 가깝다. 그래서 카드의 주인공 자리를 주고
     남는 세로 한가운데에 앉힌다 — 위로 붙여두면 아래가 텅 빈 것으로 보인다. */
  .ac-act-text {
    margin: 0;
    flex: 1; min-height: 0;
    display: grid; align-content: center;
    font-size: 13px;
    line-height: 1.45;
    color: var(--fg-soft);
    text-wrap: pretty;
    overflow: hidden;
  }

  .ac-act-ft {
    display: flex; align-items: center; justify-content: space-between;
    gap: 12px;
    font-size: 12.5px;
  }
  .ac-act-hint { color: var(--fg-mute); min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .ac-act-dur { color: var(--fg-mute); font-variant-numeric: tabular-nums; white-space: nowrap; }
  .ac-act.running .ac-act-dur { color: var(--accent); font-weight: 700; }

  .ac-act-warn {
    position: absolute; top: 14px; right: 16px;
    font-size: 11px; font-weight: 700;
    padding: 3px 8px;
    border-radius: 999px;
    background: color-mix(in oklch, var(--warn) 16%, transparent);
    color: var(--warn);
  }

  .ac-empty {
    grid-column: 1 / -1;
    display: grid; place-items: center;
    color: var(--fg-mute);
    font-size: 14px;
    border: 1px dashed var(--border);
    border-radius: var(--radius-xl);
  }

  .ac-foot {
    flex-shrink: 0;
    display: flex; align-items: center; gap: 14px;
  }
  .ac-reset {
    appearance: none;
    padding: 11px 18px;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border);
    background: var(--bg-elev);
    color: var(--fg);
    font-family: inherit; font-size: 14px; font-weight: 650;
    cursor: pointer;
    transition: border-color 130ms ease, background 130ms ease;
  }
  .ac-reset:hover:not(:disabled) { border-color: var(--fg-faint); background: var(--bg-hover); }
  .ac-reset:disabled { opacity: 0.5; cursor: not-allowed; }
  .ac-foot-note { font-size: 13px; color: var(--fg-mute); min-width: 0; }

  /* 소등 스위치. 켜져 있는 동안 위의 연출이 전부 잠기므로, 지금 어느 쪽인지가
     멀리서도 읽혀야 한다 — 스위치 모양을 쓰는 이유다. */
  .ac-toggle {
    appearance: none;
    display: inline-flex; align-items: center; gap: 10px;
    padding: 10px 18px 10px 12px;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border);
    background: var(--bg-elev);
    color: var(--fg);
    font-family: inherit; font-size: 14px; font-weight: 700;
    cursor: pointer;
    white-space: nowrap;
    transition: border-color 130ms ease, background 130ms ease, color 130ms ease;
  }
  .ac-toggle:hover:not(:disabled) { border-color: var(--fg-faint); background: var(--bg-hover); }
  .ac-toggle:disabled { opacity: 0.5; cursor: not-allowed; }
  .ac-toggle:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .ac-toggle.on {
    border-color: var(--accent);
    background: color-mix(in oklch, var(--accent) 18%, var(--bg-elev));
  }
  .ac-toggle-sw {
    width: 38px; height: 22px;
    flex-shrink: 0;
    border-radius: 999px;
    background: color-mix(in oklch, var(--fg-mute) 34%, transparent);
    position: relative;
    transition: background 180ms ease;
  }
  .ac-toggle.on .ac-toggle-sw { background: var(--accent); }
  .ac-toggle-knob {
    position: absolute; top: 3px; left: 3px;
    width: 16px; height: 16px;
    border-radius: 50%;
    background: #fff;
    box-shadow: 0 1px 3px rgba(0,0,0,0.4);
    transition: transform 180ms cubic-bezier(.2,.8,.25,1);
  }
  .ac-toggle.on .ac-toggle-knob { transform: translateX(16px); }

  .ac-light {
    margin-left: auto;
    flex-shrink: 0;
    display: inline-flex; align-items: center; gap: 9px;
    padding: 6px 6px 6px 14px;
    border-radius: 999px;
    border: 1px solid var(--border);
    background: var(--bg-elev);
    font-size: 13.5px; font-weight: 700;
    white-space: nowrap;
  }
  .ac-light-dot { width: 9px; height: 9px; border-radius: 50%; background: var(--fg-mute); }
  .ac-light-ok .ac-light-dot { background: #3ccf7a; box-shadow: 0 0 0 3px color-mix(in oklch, #3ccf7a 25%, transparent); }
  .ac-light-warn .ac-light-dot { background: var(--warn); }
  .ac-light-bad { border-color: color-mix(in oklch, #ff5a5a 60%, var(--border)); }
  .ac-light-bad .ac-light-dot { background: #ff5a5a; }
  .ac-light-bad .ac-light-text { color: #ff7a7a; }
  .ac-light-btn {
    appearance: none;
    padding: 6px 12px;
    border-radius: 999px;
    border: 1px solid var(--border);
    background: var(--bg-surface);
    color: var(--fg);
    font-family: inherit; font-size: 12.5px; font-weight: 650;
    cursor: pointer;
  }
  .ac-light-btn:hover:not(:disabled) { border-color: var(--fg-faint); }
  .ac-light-btn:disabled { opacity: 0.5; cursor: default; }

  /* 좁아지면 한 줄에 하나씩. 넷을 우겨넣으면 대본이 안 읽힌다. */
  @media (max-width: 860px) {
    .ac-grid { grid-template-columns: repeat(3, 1fr); }
    .ac-progs { grid-template-columns: repeat(2, 1fr); }
    .ac-body { padding: 68px 20px 18px; }
  }

  @media (prefers-reduced-motion: reduce) {
    .ac-act, .ac-prog, .ac-toggle, .ac-toggle-sw, .ac-toggle-knob { transition: none; }
  }
`
