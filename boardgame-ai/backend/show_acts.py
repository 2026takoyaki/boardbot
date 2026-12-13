"""발표 연출 — 버튼 하나에 조명·목소리·효과음을 묶어 둔 것.

발표에서 시스템을 보여주려면 그 순간까지 게임을 굴려야 한다. 늑대인간 밤을
보여주려면 사람을 앉히고 카드를 돌리고 역할 안내를 지나야 하는데, 발표 시간에
그럴 자리가 없다. 대신 **그 순간만 떼어** 버튼 하나로 재현한다.

버튼을 누르면 셋이 함께 나간다.

    조명    실제 게임이 그 순간에 쓰는 Scene/Cue를 **그대로** 가져다 쓴다.
            비슷하게 다시 만들지 않는다 — 그러면 게임 쪽 값을 고쳤을 때
            발표용만 옛 색으로 남고, 그 사실을 발표장에서 알게 된다.
    목소리  미리 만들어 둔 음원 파일을 튼다. 합성하지 않는다.
    효과음  게임이 쓰는 SFX를 그대로 쓴다.

## 왜 합성하지 않는가

발표장에서 실패할 수 있는 것을 전부 뺀다. 실시간 합성은 인터넷과 API 키와
Typecast 서버가 모두 살아 있어야 성립하는데, 그 셋 중 하나만 어긋나도 버튼이
조용해진다. 캐시에 기대는 것도 같은 이유로 위험하다 — 캐시 키에 목소리 설정이
들어가서, 페르소나 정의를 한 글자만 손봐도 전부 미스가 된다.

음원은 저장소에 함께 들어간다(audio/assets/show/). 만드는 법:

    python3 tools/generate_show_voices.py

문장이나 페르소나를 바꾸면 그 파일도 다시 만들어야 한다. 안 만들면 화면 자막과
실제 목소리가 다른 말을 한다 — 위 도구가 그 어긋남을 검사한다.
"""

from __future__ import annotations

import logging
import wave
from dataclasses import dataclass, replace
from pathlib import Path

from agents.personas import get_persona
from audio.catalog import show_voice_path, show_voice_url
from bulb.config import LightConfig
from bulb.scenes import (
    BLACKOUT_SCENE,
    FINALE_FANFARE,
    GOLD_BURST,
    HEARTBEAT,
    NEUTRAL_SCENE,
    SHOW_REST_SCENE,
    SHOW_VOTE_RED,
    VOTE_COUNT,
    WARN_FLASH,
    YACHT_CUES,
    Scene,
    ShowLight,
    build_werewolf_scenes,
)
from core.persona import DELIVERY_EXCITED, VoiceConfig
from games.werewolf.ontology import WerewolfPhase

logger = logging.getLogger(__name__)

# 효과음이 목소리 앞에 한 번 깔린다. 길이를 알 수 없어서(mp3라 헤더를 읽어야
# 한다) 넉넉히 잡아 둔다 — 버튼 잠금이 실제 연출보다 먼저 풀리면 발표자가
# 두 번 눌러 조명이 중간에 다시 시작한다.
_SFX_ALLOWANCE_MS = 1500

# 효과음이 끝나기 이만큼 전에 목소리가 시작한다.
#
# 효과음이 완전히 끝나고 나서 말이 시작하면 그 사이가 빈다 — 늑대 울음이
# 잦아들고 한 박자 쉰 뒤에 진행자가 입을 여는 것으로 들린다. 울음 끝물에
# 말이 얹혀야 한 덩어리로 들린다.
#
# 겹치기는 화면이 한다(frontend/src/pages/AdminConsole.jsx). 백엔드 오디오 큐는
# 한 번에 하나만 재생하도록 만들어져 있어서(태블릿이 Audio 하나를 돌려쓴다)
# 여기서는 겹칠 방법이 없다.
_VOICE_OVERLAP_MS = 500

# 밤 재현의 암전 — 색이 오르기 전에 방을 재워두는 시간. 페이드는 여기 포함되지
# 않는다(ShowLight.enter_ms). 소리도 이 뒤에 들어온다.
_NIGHT_DARK_MS = 1000

# 밤 색이 차오르는 시간. 게임보다 느리게 잡는다 — 게임에서는 진행이 밀리면
# 안 되지만 발표에서는 이 차오름 자체가 보여줄 것이다. 2.2초로는 "솨아악"
# 차오르는 느낌이 안 난다는 판정을 받아 늘렸다(2026-11-11).
_NIGHT_RISE_MS = 4500


def _night_show(scene: Scene) -> Scene:
    """게임의 밤 Scene을 발표용으로 손본다.

    어둠은 ShowLight가 직접 만든다(enter_via_dark를 끄는 이유). 게임 쪽 경로는
    어둠의 길이가 고정이라, 소리가 들어오는 시점을 거기에 맞출 수가 없다.
    """
    return replace(scene, enter_via_dark=False, transition_ms=_NIGHT_RISE_MS)


@dataclass(frozen=True)
class ShowAct:
    """발표 버튼 하나.

    id는 음원 파일 이름이기도 하다(audio/assets/show/<id>.wav). 바꾸면 파일도
    같이 바꿔야 한다.
    """

    id: str
    label: str  # 버튼에 찍히는 이름
    hint: str  # 그 아래 한 줄. 무엇이 재현되는지
    persona_id: str  # agents/personas.py 의 키
    text: str  # 화면 자막이자 음원을 만들 때 쓴 원문
    sfx: str  # SFX_REGISTRY 키. 빈 문자열이면 효과음 없음
    light: ShowLight  # 방을 어떻게 몰고 갈지 (bulb/scenes.py)
    # 말투. 빈 문자열이면 그 페르소나의 기본 말투.
    delivery: str = ""
    # 효과음이 끝나기 이만큼 전에 목소리가 시작한다. 위 상수 주석 참고.
    voice_overlap_ms: int = _VOICE_OVERLAP_MS

    @property
    def voice_url(self) -> str:
        return show_voice_url(self.id)

    @property
    def voice_path(self) -> Path:
        return show_voice_path(self.id)

    def voice(self) -> VoiceConfig:
        """이 대사를 합성할 때 쓴(그리고 다시 만들 때도 써야 하는) 목소리."""
        return get_persona(self.persona_id).voice_for(self.delivery or None)

    @property
    def persona_name(self) -> str:
        return get_persona(self.persona_id).display_name

    @property
    def light_ms(self) -> int:
        """색이 제자리에 설 때까지."""
        return self.light.total_ms

    @property
    def audio_delay_ms(self) -> int:
        """버튼을 누르고 소리가 나기까지.

        조명이 색을 올리기 시작하는 순간과 같다. 암전을 두는 연출에서는 그
        어둠이 끝나는 지점이고, 나머지는 0이다. 두 값을 따로 두면 어둠을
        늘렸을 때 소리만 옛 타이밍에 남는다.
        """
        return self.light.enter_ms

    def duration_ms(self) -> int:
        """대략의 전체 길이. 화면이 "몇 초짜리"라고 적어 두는 데 쓴다.

        정확한 종료 시점은 알 수 없다 — 효과음이 mp3라 길이를 읽으려면 헤더를
        파싱해야 하고, 목소리가 그 위에 얼마나 겹칠지는 그 길이에 달렸다.
        실제로 버튼이 풀리는 시점은 **목소리가 끝났을 때**이고, 그건 태블릿이
        안다(frontend/src/pages/AdminConsole.jsx).
        """
        voice_ms = _wav_duration_ms(self.voice_path)
        if voice_ms == 0:
            return self.light_ms
        spoken = self.audio_delay_ms + voice_ms + (_SFX_ALLOWANCE_MS if self.sfx else 0)
        return max(self.light_ms, spoken)


def _wav_duration_ms(path: Path) -> int:
    """wav 길이(ms). 읽을 수 없으면 0.

    발표 직전에 파일을 갈아끼웠는데 그게 깨진 wav여도 서버가 뜨는 것이 먼저다.
    """
    try:
        with wave.open(str(path), "rb") as handle:
            rate = handle.getframerate()
            if rate <= 0:
                return 0
            return int(handle.getnframes() * 1000 / rate)
    except (OSError, wave.Error):
        return 0


def build_show_acts(night_brightness: int | None = None) -> tuple[ShowAct, ...]:
    """발표 버튼 목록.

    야간 밝기를 인자로 받는 이유: 늑대인간 밤 색은 그 값 하나로 정해지는데,
    그 값은 현장에서 환경변수로 조정된다(LIGHT_NIGHT_BRIGHTNESS). 여기서 따로
    상수를 들고 있으면 조정한 밝기가 발표 버튼에만 반영되지 않는다.
    """
    if night_brightness is None:
        night_brightness = LightConfig.from_env().night_brightness
    night_scenes = build_werewolf_scenes(night_brightness)

    def night(phase: WerewolfPhase) -> ShowLight:
        """밤 역할 재현. 재웠다가 천천히 색을 올리고, 말이 끝나면 물러난다."""
        return ShowLight(
            scene=_night_show(night_scenes[phase.value]),
            dark_ms=_NIGHT_DARK_MS,
            rest=SHOW_REST_SCENE,
        )

    return (
        # ── 늑대인간 밤 ──
        # 밝은 방에서 곧바로 붉은색으로 갈아끼우면 조명이 "눈을 뜨세요"만 말한다.
        # 한 번 재웠다 올려야 "눈을 감으세요"까지 조명이 말해준다. 소리도 그
        # 어둠이 끝나는 지점, 즉 색이 차오르기 시작할 때 들어온다.
        #
        #   밝음 ──재움──▶ 암전 1초 ──▶ 붉게 차오름(2.2초) + 늑대 울음·멘트
        #                                        ──멘트 끝──▶ 백색으로 복귀
        ShowAct(
            id="ww_werewolf",
            label="늑대인간 기상",
            hint="밤 · 늑대인간이 서로를 확인하는 순간",
            persona_id="basic",
            text="늑대인간은 일어나세요. 서로를 확인하고 다시 눈을 감으세요.",
            sfx="wolf_sound",
            light=night(WerewolfPhase.NIGHT_WEREWOLF),
            # 늑대 울음이 7초라, 다 끝나고 말하면 그 사이가 통째로 빈다.
            # 울음이 잦아드는 구간에 멘트를 얹는다.
            voice_overlap_ms=2500,
        ),
        ShowAct(
            id="ww_seer",
            label="예언자 기상",
            hint="밤 · 예언자가 카드를 확인하는 순간",
            persona_id="basic",
            text="예언자는 일어나세요. 다른 플레이어 1명 또는 중앙 카드 2장을 확인할 수 있습니다.",
            sfx="seer_chime",
            light=night(WerewolfPhase.NIGHT_SEER),
        ),
        # ── 늑대인간 · 한 판의 뼈대 ──
        # 밤에 들어가고, 아침이 오고, 투표한다. 위의 역할 기상과 이으면 게임 한
        # 판이 통째로 된다(아래 프로그램). 문장은 전부 실제 게임의 진행 멘트이고
        # 음원도 게임이 미리 합성해 둔 것을 그대로 옮겼다 — 새로 지은 말이 없다.
        ShowAct(
            id="ww_night",
            label="밤이 됩니다",
            hint="방이 천천히 꺼진다",
            persona_id="basic",
            text="밤이 되었습니다. 모두 눈을 감아주세요.",
            sfx="",
            # 말하는 동안 꺼진다. 게임의 밤 시작(2초)보다 길게 잡는다 — "눈을
            # 감아주세요"가 끝날 때 방도 다 꺼져 있어야 한다.
            light=ShowLight(scene=replace(BLACKOUT_SCENE, name="show_night", transition_ms=3200)),
        ),
        ShowAct(
            id="ww_morning",
            label="아침이 밝습니다",
            hint="어둠에서 따뜻한 빛이 차오른다",
            persona_id="basic",
            text="아침이 밝았습니다. 모두 눈을 뜨세요.",
            sfx="",
            light=ShowLight(scene=night_scenes[WerewolfPhase.DAY_DISCUSSION.value]),
        ),
        ShowAct(
            id="ww_vote",
            label="투표 안내",
            hint="방이 붉게 선다 (색은 발표용)",
            persona_id="basic",
            text="5초 안에 투표할 사람을 지목하세요. 도중에 바꿔도 됩니다.",
            sfx="",
            # 게임의 투표색(2000K 백색)을 쓰지 않는다. 그건 손 인식을 위한 색이고
            # 밝은 발표장에서는 새벽빛과 구분이 안 된다(bulb/scenes.py SHOW_VOTE_RED).
            light=ShowLight(scene=Scene("show_vote", SHOW_VOTE_RED, 70, 1500)),
        ),
        ShowAct(
            id="ww_count",
            label="카운트다운",
            hint="1초마다 빛이 뛴다 · 투표 종료에 꺼진다 (조명은 발표용)",
            persona_id="basic",
            # 숫자 하나가 정확히 1초다. 음원을 그렇게 조립했고 조명도 같은 박자다
            # (bulb/scenes.py의 VOTE_COUNT).
            text="오, 사, 삼, 이, 일. 투표 종료!",
            sfx="",
            light=ShowLight(
                # 바탕이 암전이다. 세는 동안의 붉은빛은 큐가 직접 들고 있고,
                # 큐가 끝나면 바탕으로 돌아가므로 "투표 종료"에 불이 꺼진다.
                scene=replace(BLACKOUT_SCENE, name="show_vote_end", transition_ms=0),
                sequence=VOTE_COUNT,
                rest=SHOW_REST_SCENE,
            ),
        ),
        # ── 어느 게임에나 있는 순간 ──
        # 차례를 어기는 사람, 시간을 끄는 사람. 게임을 몰라도 아는 장면이다.
        # 문장은 규칙·템포 에이전트가 실제로 하는 말이고(agents/tools/persona_lines),
        # **조명만 발표용이다** — 게임에서는 이 순간에 조명이 움직이지 않는다.
        ShowAct(
            id="rule_break",
            label="끼어들기 제지",
            hint="차례가 아닌 사람이 손을 댔을 때 · 경고음과 함께 붉게 한 번 (조명은 발표용)",
            persona_id="angry",
            text="지금은 다른 플레이어 차례잖아. 괜히 끼어들지 마.",
            sfx="warn",
            light=ShowLight(scene=NEUTRAL_SCENE, sequence=WARN_FLASH),
            # 경고음이 짧다(0.5초 남짓). 기본값만큼 당기면 소리가 통째로 겹친다.
            voice_overlap_ms=120,
        ),
        ShowAct(
            id="slow_granny",
            label="재촉 · 할머니",
            hint="한 사람이 시간을 끌 때 · 붉은 심장박동 (조명은 발표용)",
            persona_id="granny",
            text="시간 얼마 안 남았다 이눔아.",
            sfx="",
            light=ShowLight(scene=NEUTRAL_SCENE, sequence=HEARTBEAT),
        ),
        ShowAct(
            id="slow_chung",
            label="재촉 · 충청도",
            # 조명은 할머니 때와 **같다**. 시간이 모자란 것은 같은 사실이고,
            # 성격이 바꾸는 것은 말뿐이다.
            hint="같은 상황 같은 조명, 진행자만 다르다 (조명은 발표용)",
            persona_id="chungcheong",
            text="뭘 그리 서두르셔유. 천천히 햐유~",
            sfx="",
            light=ShowLight(scene=NEUTRAL_SCENE, sequence=HEARTBEAT),
        ),
        # ── 요트 ──
        # 요트는 **지나가는 순간**이다. 이 전구가 곧 주사위 인식 조명이라 바탕이
        # 항상 백색이고, 연출은 그 위에 잠깐 얹혔다 스스로 돌아온다. 콘솔의
        # 바탕도 같은 백색이라 큐만 얹으면 실제 게임과 똑같이 보인다.
        ShowAct(
            id="yacht_score",
            label="요트 득점",
            hint="특별한 족보를 넣었을 때 · 금빛으로 번쩍",
            persona_id="shagal",
            delivery=DELIVERY_EXCITED,
            text="샤갈! 라지 스트레이트 30점입니다. 이게 되네요.",
            sfx="score_normal",
            light=ShowLight(
                scene=NEUTRAL_SCENE,
                cue=YACHT_CUES["yacht_turn_transition_highlight"],
            ),
        ),
        ShowAct(
            id="yacht_upset",
            label="요트 역전",
            hint="후반에 1등이 바뀌었을 때 · 서늘하게 번쩍",
            persona_id="angry",
            delivery=DELIVERY_EXCITED,
            text="야 역전이잖아. 1등 바뀌었다고. 이러다 다 뒤집힌다.",
            sfx="lead_change",
            light=ShowLight(
                scene=NEUTRAL_SCENE,
                cue=YACHT_CUES["yacht_turn_transition_lead_change"],
            ),
        ),
        # ── 요트 · 발표용 확장 ──
        # **실제 게임에는 없는 연출이다.** 게임의 요트 확정 큐는 금빛 한 번이다
        # (yacht_turn_transition_highlight) — 이 전구가 주사위 인식 조명이라
        # 게임 중에는 6초씩 방을 물들일 수 없다. 발표장에서는 그 제약이 없고,
        # 백색 위의 금빛 한 번은 무대에서 거의 안 보여서 따로 둔다.
        #
        # 반짝임은 전구가 스스로 돈다(color flow). 명령 두 개로 끝나서 분당
        # 명령 제한에 걸리지 않는다.
        ShowAct(
            id="yacht_legend",
            label="요트! 50점",
            hint="다섯 개가 전부 같은 눈 · 금빛으로 엇갈려 반짝 (발표용)",
            persona_id="shagal",
            delivery=DELIVERY_EXCITED,
            text="샤갈! 요트! 주사위 다섯 개가 전부 6입니다. 50점, 이게 되네요!",
            sfx="hand_legendary",
            light=ShowLight(scene=NEUTRAL_SCENE, sequence=GOLD_BURST),
        ),
        # ── 전략 에이전트 ──
        # 조명이 움직이지 않는 유일한 버튼이다. 실제 게임에서도 전략 조언에는
        # 조명 큐가 없다 — 굴림 결과를 보고 얹는 말이라 사건이 아니고, 요트
        # 구간은 어차피 백색 인식 조명이 유지되어야 한다. 여기서 없는 연출을
        # 만들어 붙이면 발표에서 보여준 것과 실물이 달라진다.
        ShowAct(
            id="strategy",
            label="전략 조언",
            hint="주사위를 읽고 다음 수를 짚어줄 때 · 조명은 그대로",
            persona_id="chungcheong",
            # 실제 게임의 코치 멘트 두 줄을 그대로 이어 쓴다
            # (coach.reroll_mechanic + coach.hand_small_straight_chase).
            #
            # 발표용으로 새 문장을 지어내지 않는 이유가 둘이다. 하나는 여기서도
            # 같은 원칙 — 보여주는 것이 실물과 같아야 한다. 다른 하나는 현실적인
            # 것으로, 이미 합성돼 캐시에 있는 문장이라 Typecast가 막혀도 음원을
            # 만들 수 있다(tools/assemble_show_voice.py).
            #
            # **문장을 고치면 음원도 다시 만들어야 한다.** 아래 두 줄은 캐시에
            # 있는 원문과 글자 하나까지 같아야 조립이 된다.
            text=(
                "남길 주사위는 트레이 한쪽 킵 존으로 옮겨두고, 나머지만 다시 굴리면 되는 겨. "
                "남은 한 개를 다시 굴려서 다섯 개를 잇는 라지 스트레이트 30점을 노려볼 수도 있슈."
            ),
            sfx="dice_recognized",
            light=ShowLight(scene=NEUTRAL_SCENE),
        ),
        # ── 마무리 ──
        # 발표의 마지막 버튼. 게임 종료음 박자에 맞춰 두 전구가 다른 색으로 터진다.
        # 이것도 실제 게임에는 없다 — 게임 종료 큐는 금빛 한 번이다.
        ShowAct(
            id="finale",
            label="피날레",
            hint="발표 마무리 · 효과음 박자에 맞춰 빛이 터진다 (발표용)",
            persona_id="basic",
            text="오늘 함께해 주셔서 감사합니다. 즐거운 게임 되세요!",
            sfx="game_end",
            light=ShowLight(scene=NEUTRAL_SCENE, sequence=FINALE_FANFARE),
        ),
    )


# ── 프로그램 — 연출 여러 개를 버튼 하나로 ─────────────────────────────────────
#
# 연출 버튼은 순간 하나씩이다. 발표에서 그걸 하나씩 누르면 누르는 사이가 비고,
# 관객 눈에는 "발표자가 효과음을 트는 것"으로 보인다. 프로그램은 그 순간들을
# 한 호흡으로 잇고, 사이를 배경음으로 채운다.
#
# 배경음이 연출의 일부다. 밝은 발표장에서는 조명이 방을 물들이지 못하므로
# 분위기의 낙차를 소리가 만들어야 한다 — 요트 테마가 흐르다 **뚝 끊기는
# 순간**이 밤의 시작이다. 영상에서 쓴 것과 같은 수다.
#
# 새 음원은 없다. 전부 위의 ShowAct와 이미 있는 BGM을 그대로 쓴다.


@dataclass(frozen=True)
class ShowStep:
    """프로그램의 한 걸음.

    kind:
      act       연출 하나 (ref = ShowAct.id). 목소리가 끝날 때까지 기다린다
      bgm       배경음 시작/교체 (ref = BGM_REGISTRY 키)
      bgm_stop  배경음 정지. ms > 0 이면 그 시간에 걸쳐 줄인 뒤 끈다
      wait      쉼 (ms)
      rest      조명을 콘솔 바탕(백색)으로
    """

    kind: str
    ref: str = ""
    ms: int = 0
    gain_db: float = -12.0
    # act 전용. 소리가 들어오는 순간(암전이 끝나는 지점)에 함께 시작할 배경음.
    # 따로 bgm 걸음으로 두면 암전 길이를 바꿨을 때 음악만 옛 타이밍에 남는다.
    bgm: str = ""
    # act 전용. 목소리가 끝난 뒤 그 색에 머무는 시간. 말이 끝나자마자 불이
    # 켜지면 여운이 없다.
    hold_ms: int = 0


@dataclass(frozen=True)
class ShowProgram:
    id: str
    label: str
    hint: str
    # 누르기 **전에** 발표자가 할 말. 게임을 모르는 사람에게 이 순간이 무엇인지
    # 알려주는 한 줄이다. 콘솔 카드에 대본으로 찍힌다.
    setup: str
    steps: tuple[ShowStep, ...]

    def act_ids(self) -> list[str]:
        return [s.ref for s in self.steps if s.kind == "act"]

    def duration_ms(self, acts: dict[str, ShowAct]) -> int:
        """대략의 전체 길이. 화면 표시와 잠금 안전망에만 쓴다."""
        total = 0
        for step in self.steps:
            if step.kind == "act" and step.ref in acts:
                total += acts[step.ref].duration_ms() + step.hold_ms
            elif step.kind in ("wait", "bgm_stop"):
                total += step.ms
        return total


# 배경음 크기. 낮게 잡는다 — 발표장에서는 노트북 스피커 소리를 마이크로 받는데,
# 그 경로에서는 음악과 말이 한 덩어리로 뭉개진다. 말이 먼저 들려야 한다.
# 현장에서 음악이 안 들리면 이 값 하나만 올리면 된다(0에 가까울수록 크다).
_BED_DB = -17.0


def build_show_programs() -> tuple[ShowProgram, ...]:
    """발표에서 누르는 버튼. 순서대로 누르면 한 편이 된다.

    앞의 둘은 **어느 게임에나 있는 순간**이다 — 차례를 어기는 사람, 시간을 끄는
    사람. 게임을 모르는 사람도 아는 장면이라 여기서 웃음이 나온다. 밝은 음악이
    이때부터 깔린다.

    뒤의 둘은 늑대인간 한 판이고, **관객이 플레이어다.** 눈을 감으라면 감고,
    가리키라면 가리킨다. 밝은 발표장에서 조명은 방을 물들이지 못하지만, 눈을
    감은 사람에게는 소리가 전부다 — 음악이 끊기고 늑대가 운다. 눈을 뜨면
    따뜻한 빛이 와 있다.
    """
    return (
        ShowProgram(
            id="rule",
            label="① 끼어들기",
            hint="경고음과 함께 붉게 한 번",
            setup="게임을 하다 보면, 자기 차례가 아닌데 손이 먼저 나가는 사람이 꼭 있습니다.",
            steps=(
                ShowStep("bgm", "yacht_walk", gain_db=_BED_DB),
                ShowStep("wait", ms=1200),
                ShowStep("act", "rule_break"),
            ),
        ),
        ShowProgram(
            id="slow",
            label="② 시간 끌기",
            hint="같은 상황, 진행자만 바꿔서 두 번",
            setup="한참을 고민하는 사람도 있죠. 진행자 성격에 따라 반응이 다릅니다.",
            steps=(
                # ①을 건너뛰고 눌러도 음악이 깔리게 한다. 이미 나오고 있으면
                # 화면이 같은 곡을 다시 틀지 않는다.
                ShowStep("bgm", "yacht_walk", gain_db=_BED_DB),
                ShowStep("act", "slow_granny"),
                ShowStep("wait", ms=700),
                ShowStep("act", "slow_chung"),
            ),
        ),
        ShowProgram(
            id="night",
            label="③ 밤",
            hint="음악이 끊기고 · 암전 → 늑대 울음 → 아침",
            setup=(
                "이번엔 마피아 게임입니다. 지금부터 여러분이 플레이어입니다. "
                "눈을 감으라고 하면, 실제로 감아주세요."
            ),
            steps=(
                # 음악을 줄이지 않고 **끊는다**. 이 낙차가 밤의 시작이다.
                ShowStep("bgm_stop"),
                ShowStep("act", "ww_night", hold_ms=600),
                ShowStep("act", "ww_werewolf", bgm="werewolf_night", gain_db=_BED_DB, hold_ms=1200),
                ShowStep("act", "ww_morning", bgm="werewolf_day", gain_db=_BED_DB),
            ),
        ),
        ShowProgram(
            id="vote",
            label="④ 투표",
            hint="다섯을 세는 동안 빛이 뛴다 · 끝나면 꺼진다",
            setup=(
                "밤사이 저희 중 한 명이 늑대인간이 됐습니다. 카운트다운이 끝나기 전에, "
                "범인 같은 사람을 손으로 가리켜 주세요."
            ),
            steps=(
                ShowStep("act", "ww_vote"),
                # 세는 동안은 음악이 없다. 숫자와 빛만 남는다.
                ShowStep("bgm_stop"),
                # 끝나면 꺼진 채로 잠깐 둔다. 곧바로 밝아지면 닫힌 느낌이 없다.
                ShowStep("act", "ww_count", hold_ms=1200),
                ShowStep("rest"),
            ),
        ),
    )
