"""The teasing director ([tease], off by default): instead of one fixed look, the censors play with you.

While something is censored it goes round and round: a build-up (a heartbeat glow that gets faster, words), a
dare ("HANDS OFF 15": keep the mouse off the censors till it's over), a countdown, and then a treat or a no.
Which one depends on your patience: it grows while you keep the mouse away, and drops when you reach for a
censor, which also gets you caught. Every round you finish starts the next one a level higher: faster heart,
longer dares. In between come surprises (a wheel, offers, red light, double or nothing) and punishments.

It only changes how censors look, never how big: worker.py draws with look(), which is the
[overlay] settings with a few of them replaced (KEYS). How much that may let through:
  - a treat has a tier, 0-4 (TIERS): how much of the picture shows at most. [tease] show is the highest there
    is; "nothing" (the default) never shows more than your own style does - a treat is then hearts. While
    escalation is on (escalate.py), it's always "nothing". Looked up again on every step, so turning it down
    works in the middle of a treat;
  - a punishment is one of the flat styles, which have nothing of the picture in them, or your own at "max";
  - with [tease] follow_scene, your own intensity goes up to two steps lighter or heavier with how intense the scene is
    (heat()). Never lighter while escalation is on;
  - with [tease] uncover, one censored part at a time is left bare for a few seconds now and then (look()'s "uncover",
    worker._Gap picks which). Both are off by default;
  - everything else is your own style.

One director for all monitors (of()). It sees where the censors are, which parts were found, how big, and where the mouse is; it
keeps its score in memory only, and nothing leaves this file.
"""
from __future__ import annotations

import collections
import math
import random
import threading
import time
from typing import NamedTuple

from . import config

KEYS = ("style", "intensity", "color", "edge", "edge_width", "edge_color", "say", "pulse_period_s", "pulse_peak",
        "pulse_floor", "pulse_level", "pulse_from", "opens", "uncover", "part_styles", "damage")  # all it may replace

STEP_S = 0.05       # it thinks at most this often
GONE_S = 1.5        # a monitor that hasn't been heard of for this long has nothing censored
AWAY_S = 3.0        # nothing censored for this long: it stops until there is
FORGET_S = 90.0     # ... and after this long it starts from the first level, with a hello
MOVED_S = 0.5       # the mouse is reaching while it moved this recently (parked on a video, it isn't)
NUDGE = 3           # px: less than this isn't moving. A mouse nobody touches trembles by a pixel now and then
WIPING_S = 0.15     # it's wiping (the steam style) while it moved this recently
GRACE_S = 1.2       # so long to stop moving after "don't move", or to go away if it was already on a censor
ASK_AGAIN_S = 60.0  # asking again sooner than this is begging
SPIN_AGAIN_S = 180.0
LEVELS = 5

# How likely a treat is at middling patience, how often a countdown is a trick, how long a dare, a build-up and
# a treat last (s), how long you may hover over a censor in a build-up, after how many noes in a row it's a
# yes, how long punishments are, how many of the wheel's names are bad ones, and how long you may wipe the steam
# (s; what you've wiped is forgotten four times slower) before it's a workout.
_MOODS = {
    "gentle": {"treat": 0.80, "trick": 0.00, "dare": (8, 14), "build": (12, 20), "stay": (8, 12), "hover": 3.0,
               "noes": 2, "hard": 0.6, "bad": 2, "wipe": 5.0},
    "playful": {"treat": 0.50, "trick": 0.25, "dare": (12, 22), "build": (18, 32), "stay": (5, 9), "hover": 2.0,
                "noes": 3, "hard": 1.0, "bad": 4, "wipe": 3.5},
    "cruel": {"treat": 0.22, "trick": 0.50, "dare": (20, 45), "build": (25, 50), "stay": (2, 4.5), "hover": 1.2,
              "noes": 6, "hard": 1.7, "bad": 6, "wipe": 2.0},
}
_PACE = {"slow": 1.6, "normal": 1.0, "fast": 0.6}
_BEAT = (3.6, 3.0, 2.4, 1.9, 1.5)  # pulse_period_s by level: a beat every 1.4 s .. 0.6 s
_GLOW = ("#ff9ecb", "#ff78b4", "#ff4f96", "#ff2f6e", "#f01840")

# Treats. A tier is an intensity of the see-through styles: at most 0.20, 0.32, 0.45, 0.60 or 0.75 of what's covered
# shows (config.TEASE_VISIBLE).
TIERS = ("max", "heavy", "medium", "light", "lightest")
_TOP = {"nothing": -1, "little": 0, "more": 2, "lots": 3, "most": 4}  # [tease] show: the highest tier
_MEDAL = ("#cd7f32", "#c9d1d9", "#ffd24a", "#ff78b4", "#8ff0ff")      # its glow, by tier
_HEARTS = ("#ff78b4", "#ff4f6e", "#b57bff", "#ffc24a", "#ff9ecb")
JACKPOT = 0.04      # how often a treat is one, + a bit for every dare kept in a row
# What it can look like: these work without the card's drawing too, those don't. The even ones show as much all the time.
TREATS = ("veil", "lace", "blinds", "mesh", "heartbeat")
CARD_TREATS = ("peek", "almost", "tiles", "searchlight", "tide", "steam", "shy", "smoke", "hologram", "curtain")
_EVEN = ("veil", "lace", "blinds", "mesh", "tiles", "hologram")
_WIPED = ("steam", "smoke")  # you clear these with the mouse
# Kinds of treat, and how often. plain: one style. climb: opens tier by tier; fading: the other way round. medley: three
# styles. blinks: open and shut again. still: lasts for as long as the mouse doesn't move.
KINDS = {"plain": 4, "climb": 2, "fading": 2, "medley": 2, "blinks": 2, "still": 1.5}

# Punishments: seconds (x the mood's), how often, the name on the wheel, the look (flat styles only).
PUNISHMENTS = {
    "lights_out": (12, 3, "LIGHTS OUT", {"style": "black"}),
    "snow": (10, 2, "A SNOWSTORM", {"style": "static"}),
    "tape": (12, 2, "KEEP OUT", {"style": "stripes", "color": "yellow"}),
    "stamp": (10, 2, "REJECTED", {"style": "label", "color": "red"}),
    "wall": (10, 2, "A WALL", {"style": "checker", "color": "red"}),
    "spreading": (12, 2, "SPREADING DARK", {"style": "black"}),               # its edge grows
    "time_out": (30, 1.5, "TIME OUT", {"style": "black"}),              # counts down; reaching makes it longer
    "sorry": (10, 1.5, "SIT STILL", {"style": "solid", "color": "#5b0f2e"}),  # counts down while the mouse is still
    "cold": (25, 1, "COLD SHOULDER", {}),                                    # not a word, not a glow
    "double": (5, 1, "A DOUBLE DARE", {"style": "black"}),                   # the next dare is twice as long
    "cancelled": (5, 1, "NO NEXT TREAT", {"style": "black"}),                # the next treat is hearts
    "back_to_one": (5, 1, "LEVEL ONE", {"style": "black"}),              # the level, and the row of kept dares
    "workout": (0, 0, "", {"style": "black"}),  # never by chance, only for wiping too much. As long as WORKOUTS says
}
# What to do for wiping too much: the words, how many (x the mood's "hard", and more every time), seconds for each.
WORKOUTS = (
    ("{r} PUSH-UPS", 10, 3.0), ("{r} SQUATS", 15, 2.5), ("{r} SIT-UPS", 12, 3.0), ("{r} LUNGES", 12, 3.0),
    ("{r} JUMPING JACKS", 25, 1.2), ("{r} BURPEES", 5, 5.0), ("{r} CALF RAISES", 20, 1.5), ("{r} HIGH KNEES", 30, 0.8),
    ("{r} LEG RAISES", 10, 3.0), ("PLANK, {r} SEC", 30, 1.0), ("WALL SIT, {r} SEC", 30, 1.0), ("ARMS UP, {r} SEC", 40, 1.0),
)
READY_S, WAIT_S = 8.0, 120.0  # time to get down on the floor; and how long it waits, all in all, for you to let go of the mouse
# How often: after being caught, after a no, and for no reason at all (each time a rest ends).
_PUNISH = {"never": (0, 0, 0), "sometimes": (0.5, 0.15, 0.06), "often": (0.9, 0.40, 0.16)}
SURPRISE = 0.30     # how often a rest ends in a surprise
GIFT = 0.08         # ... and a build-up in a small treat, just like that
GAMBLE = 0.25       # ... and a treat in "double or nothing?"

LINES = {
    "hello": ("WELL, HELLO", "BACK AGAIN?", "THERE YOU ARE", "LOOKING FOR SOMETHING?", "MISSED ME?", "OH, IT'S YOU",
              "I KNEW YOU'D BE BACK", "COULDN'T STAY AWAY?", "RIGHT ON TIME", "SIT DOWN. EYES UP", "SHALL WE PLAY?",
              "BACK FOR MORE?"),
    "build": (
        ("JUST LOOKING?", "TAKE YOUR TIME", "NOTHING TO SEE YET", "CURIOUS?", "PATIENCE", "ALL IN GOOD TIME",
         "WHAT'S THE HURRY?", "I'M NOT IMPRESSED YET", "YOU CAN LOOK. AT THIS", "EYES ON ME", "SETTLE IN",
         "LET'S SEE HOW YOU BEHAVE"),
        ("GETTING WARMER", "SLOWLY NOW", "KEEP DREAMING", "STILL HERE?", "NOT YET", "I CAN SEE YOU LEANING IN",
         "WARM. NOT WARM ENOUGH", "GOOD THINGS ARE HIDDEN", "YOU'RE DOING FINE. SO FAR", "HANDS TO YOURSELF",
         "MAYBE. IF YOU'RE GOOD", "THINKING ABOUT IT?"),
        ("SO CLOSE", "WANT IT?", "BREATHE", "HOLD ON", "ALMOST...", "WHAT WOULD YOU GIVE?", "DON'T LOOK AWAY NOW",
         "YOU WANT IT SO BADLY", "A LITTLE LONGER", "IT'S RIGHT BEHIND THIS", "SQUIRMING ALREADY?",
         "JUST ONE MORE MINUTE"),
        ("YOU'RE STARING", "FEEL THAT HEARTBEAT?", "DON'T YOU DARE", "SAY PLEASE", "EASY NOW",
         "I COULD SHOW YOU. I WON'T", "YOUR HAND IS SHAKING", "LOOK HOW PATIENT YOU ARE", "I DECIDE WHEN",
         "THAT'S IT. SUFFER A LITTLE", "HOW LONG CAN YOU LAST?", "SAY IT NICELY"),
        ("SO VERY CLOSE", "CAN YOU TAKE MORE?", "BEG FOR IT", "DON'T MOVE", "NOT ONE INCH", "ONE WORD AND IT'S YOURS",
         "YOU'D DO ANYTHING NOW", "SO GOOD. SO CLOSE. SO NO", "RIGHT ON THE EDGE", "HOLD IT. HOLD IT...",
         "I LOVE WATCHING YOU WAIT", "MINE TO GIVE. OR NOT"),
    ),
    "dare": ("HANDS OFF {n}", "DON'T TOUCH {n}", "BE GOOD FOR {n}", "WAIT FOR IT {n}", "STAY STILL {n}",
             "NO TOUCHING FOR {n}", "SIT ON YOUR HANDS {n}", "EYES ONLY {n}", "SHOW ME PATIENCE {n}",
             "HANDS WHERE I SEE THEM {n}", "PROVE IT TO ME {n}", "RESIST {n}", "NOT A FINGER {n}"),
    "treat": ("GOOD. ENJOY IT", "YOU EARNED THIS", "JUST FOR YOU", "ONLY FOR A MOMENT", "SINCE YOU ASKED",
              "WELL BEHAVED. HERE", "A REWARD, FOR ONCE", "DON'T WASTE IT", "I'M FEELING GENEROUS", "THERE YOU GO"),
    "tier": (
        ("A TINY GLIMPSE", "THAT'S ALL YOU GET", "BLINK AND YOU MISS IT", "CRUMBS FOR YOU", "HARDLY ANYTHING. ENJOY",
         "SQUINT A LITTLE"),
        ("A LITTLE TASTE", "A BIT MORE THIS TIME", "DON'T GET USED TO IT", "JUST ENOUGH TO WANT MORE", "A SMALL MERCY",
         "SAVOUR IT"),
        ("A PROPER PEEK", "YOU'VE BEEN GOOD", "GO ON, LOOK", "NOW YOU'RE GETTING SOMEWHERE", "HALF THE STORY",
         "THAT'S WORTH WAITING FOR"),
        ("A GOOD LONG LOOK", "NOW WE'RE TALKING", "LUCKY YOU", "DRINK IT IN", "YOU MUST BE MY FAVOURITE",
         "EYES WIDE OPEN"),
        ("THE BIG ONE", "NEARLY EVERYTHING", "YOU REALLY EARNED IT", "YOU WIN THIS ONE", "REMEMBER WHO LET YOU",
         "LOOK WHILE YOU CAN"),
    ),
    # treats that need the mouse say so, and some have words of their own
    "steam": ("GO ON, WIPE IT", "YOU MAY TOUCH NOW", "WIPE IT. GENTLY", "IT FOGS OVER, BE QUICK",
              "A LITTLE WIPE. NOT MORE", "USE YOUR WIPES WISELY"),
    "smoke": ("WAVE THE SMOKE AWAY", "WHERE THERE'S SMOKE...", "SWIRL IT. GENTLY", "IT DRIFTS BACK, YOU KNOW",
              "SOMETHING'S IN THE SMOKE", "FAN IT A LITTLE"),
    "curtain": ("CURTAIN UP", "AND NOW, THE MAIN ACT", "THE SHOW BEGINS", "FRONT ROW SEATS, JUST FOR YOU",
                "PLEASE TAKE YOUR SEAT", "ONE NIGHT ONLY"),
    "hologram": ("HELP ME, YOU'RE MY ONLY HOPE", "STRAIGHT FROM THE FUTURE", "BAD SIGNAL. GOOD VIEW", "NOT QUITE REAL. YET"),
    "peek": ("COME CLOSER", "ONE LITTLE PEEK", "FOLLOW YOUR MOUSE", "A KEYHOLE, JUST FOR YOU"),
    "shy": ("LOOK, DON'T TOUCH", "TOO CLOSE AND IT HIDES", "SO SHY. KEEP BACK", "HANDS AWAY AND IT OPENS"),
    "climb": ("WATCH IT OPEN UP", "MORE... AND MORE...", "BIT BY BIT", "STEP BY STEP"),
    "fading": ("ENJOY IT WHILE IT LASTS", "IT'S SLIPPING AWAY", "GOING, GOING...", "IT WON'T LAST"),
    "medley": ("ONE OF EACH", "CAN'T DECIDE EITHER", "THREE LITTLE TASTES", "A BIT OF EVERYTHING"),
    "blinks": ("DON'T BLINK", "NOW YOU SEE IT...", "OPEN. SHUT. OPEN. SHUT", "TRY TO KEEP UP"),
    "still": ("MOVE AND IT'S OVER", "DON'T MOVE A FINGER", "STAY PUT AND KEEP IT", "HANDS OFF, EYES ON"),
    "jackpot": ("JACKPOT!", "JACKPOT! ENJOY", "JACKPOT! LUCKY THING"),
    "gift": ("HERE. HAVE ONE", "DON'T SAY I'M NEVER NICE", "A LITTLE SOMETHING", "YOU LOOKED LIKE YOU NEED IT"),
    "moved": ("YOU MOVED", "I SAID DON'T MOVE", "THAT WAS A TWITCH", "CAN'T EVEN SIT STILL?"),
    "no_treat": ("CANCELLED, REMEMBER?",),
    "over": ("THAT'S ENOUGH", "AND IT'S GONE", "SHOW'S OVER", "DID YOU BLINK?", "TIME'S UP", "BACK UNDER COVER",
             "HOPE YOU WERE LOOKING", "WANT MORE? EARN IT", "ALL GONE"),
    "denied": ("NO.", "NOT TODAY", "DENIED", "MAYBE NEXT TIME", "YOU THOUGHT SO?", "NOT GOOD ENOUGH", "TRY AGAIN",
               "ABSOLUTELY NOT", "ASK AGAIN. I DARE YOU", "HOW ABOUT NO", "CLOSE. BUT NO", "AWW. NO", "KEEP WAITING",
               "I CHANGED MY MIND", "NOT WITH THAT ATTITUDE"),
    "caught": ("CAUGHT YOU", "HANDS OFF", "I SAW THAT", "TOO GREEDY", "NO TOUCHING", "START OVER", "BAD HANDS",
               "WHAT DID I SAY?", "YOU HAD ONE JOB", "COULDN'T HELP YOURSELF?", "THAT WILL COST YOU", "SO PREDICTABLE",
               "DID I SAY YOU COULD?"),
    "begging": ("BEGGING ALREADY?", "ASK ME LATER", "I HEARD YOU", "PATIENCE, I SAID", "AGAIN? HOW CUTE",
                "BEGGING SUITS YOU", "LOUDER. STILL NO"),
    # perks
    "pass": ("ONE FREE PASS FOR YOU", "NEXT SLIP IS FORGIVEN"),
    "short": ("NEXT DARE IS A SHORT ONE", "I'LL GO EASY ON YOU"),
    "luck": ("LUCK IS ON YOUR SIDE", "NEXT ONE WILL BE BETTER"),
    "forgiven": ("I'LL ALLOW IT. ONCE", "PASS USED. CAREFUL", "I'LL PRETEND I DIDN'T SEE"),
    # surprises
    "offer": ("TOUCH: LITTLE. WAIT: MORE {n}", "NOW, OR BETTER IN {n}?"),
    "took": ("COULDN'T WAIT?", "IMPATIENT. FINE", "GRABBY. SMALL ONE THEN"),
    "waited": ("GOOD THINGS TAKE TIME", "WORTH THE WAIT", "SEE? PATIENCE PAYS"),
    "freeze": ("FREEZE! {n}", "RED LIGHT! {n}", "DON'T MOVE! {n}"),
    "froze": ("GREEN LIGHT. WELL DONE", "LIKE A STATUE", "GOOD. NOT A TWITCH"),
    "gamble": ("DOUBLE OR NOTHING? {n}", "TOUCH TO DOUBLE IT {n}"),
    "won": ("YOU WIN. AGAIN!", "DOUBLED!", "LUCKY. DON'T PUSH IT"),
    "lost": ("YOU LOSE", "NOTHING IT IS", "THE HOUSE ALWAYS WINS"),
    "no_bet": ("PLAYING IT SAFE", "WISE. OR SCARED?", "NO NERVE?"),
    "nothing": ("NOTHING. HA", "BETTER LUCK NEXT SPIN", "THE WHEEL SAYS NO"),
    # punishments
    "lights_out": ("LIGHTS OUT", "THINK ABOUT IT IN THE DARK", "SIT IN THE DARK"),
    "snow": ("NO SIGNAL FOR YOU", "LOST THE PICTURE", "NOTHING BUT STATIC"),
    "tape": ("KEEP OUT", "DO NOT CROSS", "THIS AREA IS CLOSED"),
    "stamp": ("REJECTED", "NOT FOR YOU", "BANNED", "APPLICATION DENIED"),
    "wall": ("STOP RIGHT THERE", "WRONG WAY", "TALK TO THE WALL"),
    "spreading": ("IT'S SPREADING", "LOOK WHAT YOU DID", "IT GROWS WHEN YOU'RE GREEDY"),
    "time_out": ("TIME OUT {n}", "IN THE CORNER {n}"),
    "sorry": ("SIT STILL AND BE SORRY {n}", "NOT A TWITCH {n}"),
    "cold": ("I'M IGNORING YOU", "WE'RE NOT TALKING", "COME BACK WHEN YOU'RE NICE"),
    "double": ("NEXT DARE: TWICE AS LONG", "I'LL COUNT SLOWER NEXT TIME", "HOPE YOU LIKE WAITING"),
    "cancelled": ("NEXT TREAT: CANCELLED", "NO TREAT NEXT TIME", "YOU JUST LOST ONE"),
    "back_to_one": ("BACK TO LEVEL ONE", "ALL THAT WORK, GONE", "ALL THE WAY DOWN AGAIN"),
    "because": ("JUST BECAUSE", "NO REASON", "I FELT LIKE IT", "BECAUSE I CAN", "DON'T ASK WHY"),
    # now and then, by what's censored
    "breasts": ("EYES UP HERE", "STOP STARING", "MY FACE IS UP THERE", "EYES. UP. HERE", "LOST IN THE VIEW?",
                "YOU'RE NOT EVEN BLINKING"),
    "butts": ("NOT TURNING ROUND", "LEAVING SO SOON?", "WALK AWAY WITH ME", "TURNING MY BACK ON YOU",
              "ENJOYING THE VIEW?", "KEEP UP IF YOU CAN"),
    # the scene got more intense, so the censor's heavier now; or less, and it's lighter ([tease] follow_scene)
    "hotter": ("TOO MUCH FOR YOU", "THAT'S GETTING INTENSE", "THIS PART I'M HIDING", "OH, NOW IT GETS GOOD", "HEAVY SCENE. HEAVY CENSOR",
               "THE GOOD BIT? NOT FOR YOU", "GETTING HOT. COVERING UP", "YOU WISH YOU COULD SEE THIS", "WOW. SHAME YOU CAN'T SEE",
               "HOTTER SCENE, LESS FOR YOU", "BLURRIER. ON PURPOSE", "YOU'D LOVE THIS PART", "THE BETTER IT GETS, THE LESS",
               "THICKER. JUST FOR YOU", "I SAW THAT. YOU DIDN'T", "RIGHT WHEN IT GETS GOOD", "OH NO. WHERE DID IT GO?",
               "THIS IS WHERE YOU LOSE", "MORE ACTION, MORE CENSOR", "STEAMY. FOR THE OTHERS", "YOU WERE ENJOYING THAT",
               "BEST PART. WORST VIEW", "TURNING IT UP. FOR ME", "CAN'T HAVE YOU SEEING THAT"),
    "cooler": ("CALMER NOW. HAVE A LITTLE", "THIS BIT YOU CAN HANDLE", "NOTHING MUCH ON. LOOK CLOSER", "THINNER NOW. SEE ANYTHING?",
               "A TAME ONE. HERE YOU GO", "EASY SCENE, EASY CENSOR", "YOU MISSED THE BEST PART", "SOFTER NOW. DON'T GET IDEAS",
               "OH, IT'S OVER? TOO BAD", "COOLING DOWN. SO MUST YOU", "THE BORING BIT IS YOURS", "I'LL LOOSEN IT A LITTLE",
               "SAFE ENOUGH FOR YOU", "NOW THAT IT'S HARMLESS...", "BACK TO THE MILD STUFF", "LIGHTER. YOU'RE WELCOME",
               "SEE? I CAN BE KIND", "A CLEARER VIEW OF LESS", "THIS MUCH YOU MAY SEE", "HERE, THE LEFTOVERS",
               "BARELY WORTH HIDING", "SLOWING DOWN? SO AM I", "SQUINT. YOU'RE ALMOST THERE", "LESS TO HIDE, LESS TO BEG"),
    # a part that was left bare is covered again ([tease] uncover)
    "slipped": ("OOPS. DID IT SLIP?", "YOU SAW NOTHING", "WHO LEFT THAT OPEN?", "FORGET YOU SAW THAT", "THAT WASN'T FOR YOU",
                "HOW DID THAT GET OUT?", "WERE YOU QUICK ENOUGH?", "MY HAND SLIPPED", "THERE. ALL TIDY AGAIN",
                "FREE SAMPLE. ALL GONE", "BLINKED? YOUR PROBLEM", "IT WON'T STAY OPEN TWICE", "I MEANT TO DO THAT",
                "ONE SECOND OF FREEDOM", "BET YOU WANT THAT BACK", "HOPE YOU TOOK A PICTURE"),
    # wiping the steam too much: a warning, then what the workout is for, while the mouse still moves, and afterwards
    "easy": ("EASY. NOT TOO MUCH", "CAREFUL WITH THAT HAND", "LAST WARNING", "KEEP WIPING. I DARE YOU"),
    "wiped": ("TOO MUCH WIPING", "YOU WIPED TOO MUCH", "GREEDY HANDS. ON THE FLOOR", "THOSE HANDS NEED WORK"),
    "workout": ("HANDS OFF THE MOUSE", "MOUSE DOWN. GET MOVING", "I'M WAITING. LET GO OF IT"),
    "done": ("GOOD. LESSON LEARNED?", "OUT OF BREATH? GOOD", "NOW WIPE LESS", "THAT'S BETTER"),
}
PERKS = ("pass", "short", "luck")

# How intense a scene is: what each part counts for when it fills a good part of the picture (BIG of its width and height)
# or more. Tiny, it's half that. Also what isn't censored counts, it says as much about the scene.
_HEAT = {"FEMALE_GENITALIA_EXPOSED": 0.65, "MALE_GENITALIA_EXPOSED": 0.65, "ANUS_EXPOSED": 0.65, "FEMALE_BREAST_EXPOSED": 0.40,
         "BUTTOCKS_EXPOSED": 0.40, "FEMALE_GENITALIA_COVERED": 0.25, "ANUS_COVERED": 0.25, "FEMALE_BREAST_COVERED": 0.15,
         "BUTTOCKS_COVERED": 0.15, "BELLY_EXPOSED": 0.05, "MALE_BREAST_EXPOSED": 0.05}
BIG = 0.3
# Between the five steps, two lighter than your own intensity to two heavier. Chosen on 4800 frames of video: 10, 16, 28, 27
# and 19% of the time (EXPERIMENTS.md, Phase 12). One bare part alone is the lightest step.
SCENES = (0.45, 0.58, 0.68, 0.77)
STICKY = 0.04       # so far past the edge before it changes: no hopping to and fro
HEATS_S, COOLS_S = 2.0, 4.0  # it's smoothed: how quickly it goes up, and down
SCENE_AGAIN_S = 10.0  # not again sooner than this
REMARK_S = 2.5      # how long it says something about it
_FLAT = ("black", "white", "solid", "label", "spotlight")  # their intensity does nothing (or something else): these don't follow
_FREE = ("build", "rest", "dare")  # the acts with your own style and nothing you have to read: there's room for a remark
# Parts left bare now and then: so long (s) from one to the next. How long is half a treat of the mood.
_UNCOVER = {"never": None, "sometimes": (25, 70), "often": (8, 25)}


def heat(finds) -> float:
    """How intense what was found on a monitor is, 0 to 1. finds: (label, share of the picture) of each."""
    size = collections.Counter()
    for label, share in finds:
        size[label] += share
    calm = 1.0
    for label, share in size.items():
        calm *= 1 - _HEAT.get(label, 0.0) * (0.5 + 0.5 * min(1.0, math.sqrt(share) / BIG))
    return 1 - calm


class _Seen(NamedTuple):
    """What a monitor had to say last."""
    when: float
    areas: list      # what's censored, on the whole desktop
    labels: set
    on: object       # look()'s
    finds: list      # look()'s


class Director:
    def __init__(self, cfg: dict, rng: random.Random | None = None, mouse=None):
        self.cfg = cfg
        self.rng = rng or random.Random()
        self._mouse = mouse or _cursor
        self._lock = threading.Lock()
        self._seen: dict = {}      # monitor -> _Seen
        self._last_step = -1e9
        self._over: dict = {}      # what's replaced now
        self._now, self._o = 0.0, config.DEFAULTS["overlay"]
        self._start_over()

    def _start_over(self) -> None:
        self.act, self.since, self.until = "away", 0.0, 0.0
        self.level, self.patience, self.streak = 0, 0.5, 0
        self.noes = 0
        self.score = {"rounds": 0, "treats": 0, "denials": 0, "caught": 0, "best_hands_off_s": 0,
                      "punished": 0, "surprises": 0, "jackpots": 0, "best_streak": 0, "workouts": 0}
        self.perks: set = set()
        self._hands_off = self._hover = 0.0
        self._last_on = self._moved = self._asked = self._spun = self._ignore = self._warned = -1e9
        self._dt = self._wiped = 0.0  # (_wiped: how long you've been wiping the steam, s)
        self._room = 99.0          # how many letters fit on the widest censor
        self._at = None
        self._line, self._line_at, self._recent = "", -1e9, []
        self._next = "build"       # what a countdown ends in
        self._plain = True         # the last rest didn't end in a surprise
        # the next treat, if something decided about it: tiers more, exactly this tier, x as long, hearts only
        self._more, self._tier, self._long, self._cancelled = 0, None, 1.0, False
        self._dare_x = 1.0
        self._plan, self.kind, self._last_kind, self._last_style = None, "", "", ""
        self._treat_from = 0.0
        self.penalty = self.task = self._last_task = self._warning = ""
        self._wheel: list = []     # names it passes, and what the last one means
        self._first = ""
        self._cool()
        self._remark, self._remark_at = "", -1e9
        self._slip, self._slips, self._slip_at = None, 0, None  # (monitor, number) left bare now, or None; when that changes

    def _cool(self) -> None:
        """Back to your own intensity, until the scene has been looked at for a while."""
        self._heat, self._step_at, self._scene_at = sum(SCENES[1:3]) / 2, 2, -1e9

    # --- what the rest of the app calls
    def look(self, who, o: dict, areas, labels, t: float, on=None, finds=()) -> dict:
        """The [overlay] settings to draw with. who: the monitor; areas: what's censored on it, (x, y, w, h) on
        the whole desktop; labels: what those are; on(x, y): whether that place is on a censor as it's drawn (None:
        anywhere in the areas is); finds: all that the last scan found there, (label, share of the picture). With
        "uncover" in it, one part on this monitor is left bare, another one for every number."""
        s = self.cfg["tease"]
        if not s["enabled"]:
            if self.act != "away":
                with self._lock:
                    self._start_over()
                    self._over = {}
            return o
        with self._lock:
            self._seen[who] = _Seen(t, list(areas), set(labels), on, list(finds))
            if t - self._last_step >= STEP_S:
                self._step(t, s, o)
            slip = {"uncover": self._slip[1]} if self._slip and self._slip[0] == who else {}
            # (a style of its own for a part is only instead of yours, not of a treat's or a punishment's)
            over = dict(self._over, part_styles={}) if "style" in self._over else self._over
            return dict(o, **over, **slip) if over or slip else o

    def ask(self) -> str:
        """Ask for a treat (the tray's "Ask nicely"). What it says to that."""
        s = self.cfg["tease"]
        with self._lock:
            t = self._now
            if not s["enabled"] or self.act == "away":
                return "There's nothing to ask for right now."
            if self.act == "treat":
                return "You're getting it already."
            if self.act == "punish":
                return "You're being punished. Asking doesn't help."
            if self.act in ("dare", "countdown"):
                self.until += 5 if self.act == "dare" else 0
                return "Not while I'm counting." + (" That's five more seconds." if self.act == "dare" else "")
            if self.act in ("wheel", "offer", "freeze", "gamble"):
                return "Finish this first."
            again, self._asked = t - self._asked < ASK_AGAIN_S, t
            chance = (0.3 + 0.5 * self.patience) * {"gentle": 1.3, "cruel": 0.4}.get(s["mood"], 1.0)
            if not again and self.rng.random() < chance:
                self._next = "treat"
                self._enter("countdown", t, s)
                return "Since you asked so nicely..."
            self.patience = max(0.0, self.patience - (0.15 if again else 0.05))
            if again and self.rng.random() < _PUNISH[s["punish"]][0]:
                self._punish(t, s)
                return "Begging has a price."
            self._enter("dare", t, s)
            self._line = self._pick("begging")
            return "Begging won't help. Earn it." if again else "Not yet. Earn it first."

    def spin(self) -> str:
        """Spin the wheel now (the tray's button)."""
        s = self.cfg["tease"]
        with self._lock:
            t = self._now
            if not s["enabled"] or self.act == "away":
                return "There's nothing to spin for right now."
            if self.act not in ("hello", "build", "rest"):
                return "Finish this first."
            if t - self._spun < SPIN_AGAIN_S:
                return f"The wheel needs a rest: {int(SPIN_AGAIN_S - t + self._spun) + 1} seconds."
            self._spun = t
            self._enter("wheel", t, s)
            return "Round and round it goes..."

    def status(self) -> dict:
        with self._lock:
            return {"enabled": bool(self.cfg["tease"]["enabled"]), "act": self.act, "level": self.level + 1,
                    "patience": round(self.patience, 2), "streak": self.streak, "perks": sorted(self.perks),
                    "treat": self.kind if self.act == "treat" else None,
                    "punishment": self.penalty if self.act == "punish" else None,
                    "task": self.task if self.act == "punish" and self.penalty == "workout" else None,
                    "scene": self._step_at + 1 if self.act != "away" and self._follows(self.cfg["tease"], self._o) else None,
                    "uncovering": self._slip is not None,
                    **{k: round(v) for k, v in self.score.items()}}

    # --- thinking
    def _step(self, t: float, s: dict, o: dict) -> None:
        dt = self._dt = min(0.25, max(0.0, t - self._last_step))
        self._last_step = self._now = t
        self._o = o
        seen = [x for x in self._seen.values() if t - x.when < GONE_S]
        areas = any(x.areas for x in seen)
        if areas:
            self._room = max(w for x in seen for _, _, w, _ in x.areas) * 0.8 / 9  # (as gpu_draw.words_on)
            if self.act == "away":
                fresh = t - self._last_on > FORGET_S
                if fresh:
                    self.level, self.patience, self.streak = 0, 0.5, 0
                    self._cool()
                self._enter("hello" if fresh else "rest", t, s)
            self._last_on = t
        elif t - self._last_on > AWAY_S and not (self.act == "punish" and self.penalty == "workout"):  # (that's seen through)
            self.act, self._over, self._hands_off, self._slip, self._slip_at = "away", {}, 0.0, None, None
            return
        there, reaching = self._reaching(t, seen) if s["follow_mouse"] else (False, False)
        reaching = reaching and t >= self._ignore
        self._hover = self._hover + dt if reaching else 0.0
        wiping = (there and t - self._moved < WIPING_S and o.get("gpu_drawing", True)
                  and self._over.get("style", o.get("style")) in _WIPED)
        self._wiped = self._wiped + dt if wiping else max(0.0, self._wiped - dt / 4)
        if reaching:
            self._hands_off = 0.0
        elif areas:
            self._hands_off += dt
            self.patience = min(1.0, self.patience + dt * 0.004)
            self.score["best_hands_off_s"] = max(self.score["best_hands_off_s"], self._hands_off)
        if not (s["follow_mouse"] and self._touched(t, s)) and t >= self.until:
            self._go_on(t, s, _MOODS[s["mood"]])
        if s["follow_scene"]:
            self._watch(t, s, o, seen)
        else:
            self._cool()
        self._uncover(t, s, o)
        self._over = self._dress(t, s, o)

    # --- the scene, and parts left bare
    def _follows(self, s: dict, o: dict) -> bool:
        return bool(s["follow_scene"]) and o.get("style") not in _FLAT and o.get("intensity") in config.INTENSITY

    def _strength(self, o: dict, step: int) -> str:
        """Your own intensity, as this step of a scene has it."""
        names = list(config.INTENSITY)
        change = max(0, step - 2) if self.cfg.get("_escalated") else step - 2
        return names[min(len(names) - 1, max(0, names.index(o["intensity"]) + change))]

    def _watch(self, t: float, s: dict, o: dict, seen: list) -> None:
        """How intense the scene is; when that changes for good, so does the censor, with a word about it."""
        found = [heat(x.finds) for x in seen if x.areas and x.finds]
        if found:  # (nothing found just now: a scan that missed, it stays as it was)
            more = max(found) - self._heat
            self._heat += more * (1 - math.exp(-self._dt / (HEATS_S if more > 0 else COOLS_S)))
        step = self._step_at
        while step < 4 and self._heat > SCENES[step] + STICKY:
            step += 1
        while step > 0 and self._heat < SCENES[step - 1] - STICKY:
            step -= 1
        if step == self._step_at or not self._follows(s, o) or not self._quiet(t, REMARK_S) or t - self._scene_at < SCENE_AGAIN_S:
            return
        was, now = (list(config.INTENSITY).index(self._strength(o, x)) for x in (self._step_at, step))
        self._step_at = step
        if was != now:  # (yours may be the heaviest already)
            self._scene_at = self._remark_at = t
            self._remark = self._pick("hotter" if now > was else "cooler")

    def _quiet(self, t: float, lasts: float) -> bool:
        """Whether nothing else is going on now, nor will be for so long."""
        return (self.act in _FREE and t - self.since > 3.0 and self.until - t > lasts + 0.5 and self._slip is None
                and t - self._remark_at > REMARK_S and t - self._warned > 1.5)

    def _uncover(self, t: float, s: dict, o: dict) -> None:
        """Now and then a part is left bare for a moment. Only in between, so it's covered again before anything it has to
        say on the censors."""
        between = self.rng.uniform
        often = _UNCOVER[s["uncover"]] if o.get("style") != "spotlight" and not self.cfg.get("_escalated") else None
        if often is None:
            self._slip = self._slip_at = None
        elif self._slip is not None and (self.act not in _FREE or t >= self._slip_at):
            self._slip, self._slip_at = None, t + between(*often)
            self._ignore = max(self._ignore, t + GRACE_S)  # the mouse may be right there: a moment to get away
            if self.act in _FREE:
                self._remark, self._remark_at = self._pick("slipped"), t
        elif self._slip_at is None:
            self._slip_at = t + between(*often)
        elif self._slip is None and t >= self._slip_at:
            lasts = between(*_MOODS[s["mood"]]["stay"]) / 2
            where = [who for who, x in self._seen.items() if t - x.when < GONE_S and x.areas]
            if where and self._quiet(t, lasts + REMARK_S):
                self._slips += 1
                self._slip, self._slip_at = (self.rng.choice(where), self._slips), t + lasts

    def _touched(self, t: float, s: dict) -> bool:
        """What the mouse did, where that matters. True: it ended the act."""
        act, touch = self.act, self._hover > 0.15
        moved = self._moved > self.since + GRACE_S
        if s["punish"] != "never" and act != "punish":
            limit = _MOODS[s["mood"]]["wipe"]
            if self._wiped > limit:  # (told in words, or it's one of the others)
                self._wiped, self.patience = 0.0, max(0.0, self.patience - 0.25)
                self._punish(t, s, "workout" if s["words"] else None, "wiped")
                self._hover, self._moved = 0.0, -1e9
                return True
            if self._wiped > 0.6 * limit and t - self._warned > 5.0:
                self._warning, self._warned = self._pick("easy"), t
        if act == "dare" and touch or act == "build" and self._hover > _MOODS[s["mood"]]["hover"] or act == "freeze" and moved:
            self._caught(t, s, "moved" if act == "freeze" else "caught")
        elif act == "offer" and touch:
            self._tier, self._long = 0, 0.5
            self._enter("treat", t, s, "took")
        elif act == "gamble" and touch:
            if self.rng.random() < 0.5:
                self._more, self._long = 1, 2.0
                self._enter("treat", t, s, "won")
            elif self.rng.random() < _PUNISH[s["punish"]][0]:
                self._punish(t, s, say="lost")
            else:
                self._enter("rest", t, s, "lost")
        elif act == "treat" and self.kind == "still" and moved:
            self._enter("rest", t, s, "moved")
        elif act == "punish" and self.penalty == "time_out" and touch and self._extra < 30:
            self.until, self._extra, self._hover = self.until + 5, self._extra + 5, 0.0
            return False
        elif act == "punish" and self.penalty == "sorry" and moved and t - self.since < 60:
            self.until, self._moved = t + self._lasts, -1e9  # from the start again
            return False
        elif act == "punish" and self.penalty == "workout" and t - self._moved < MOVED_S and self._extra < WAIT_S:
            self.until, self._extra = self.until + self._dt, self._extra + self._dt  # no push-ups with a hand on the mouse
            return False
        else:
            return False
        self._hover, self._moved = 0.0, -1e9  # left lying there it isn't reaching: only when it moves again
        return True

    def _caught(self, t: float, s: dict, line: str) -> None:
        if "pass" in self.perks:
            self.perks.discard("pass")
            self._enter("rest", t, s, "forgiven")
            return
        self.patience = max(0.0, self.patience - 0.25)
        self.score["caught"] += 1
        self.level = max(0, self.level - 1)
        self.streak = 0
        self._enter("caught", t, s, line)

    def _go_on(self, t: float, s: dict, mood: dict) -> None:
        """An act is over: what comes next."""
        act, chance = self.act, self.rng.random
        caught, denied, random_ = _PUNISH[s["punish"]]
        if act in ("hello", "rest"):
            if act == "rest" and s["surprises"] and self._plain and chance() < SURPRISE:
                self._plain = False
                self._enter(self.rng.choice(("wheel", "offer", "freeze") if s["follow_mouse"] else ("wheel",)), t, s)
            elif act == "rest" and chance() < random_:
                self._punish(t, s, say="because")
            else:
                self._plain = True
                self._enter("build", t, s)
        elif act == "build":
            if s["surprises"] and chance() < GIFT:
                self._tier, self._long = 0, 0.6
                self._enter("treat", t, s, "gift")
            else:
                self._enter("dare", t, s)
        elif act == "dare":  # kept to
            self.score["rounds"] += 1
            self.streak += 1
            self.score["best_streak"] = max(self.score["best_streak"], self.streak)
            self.patience = min(1.0, self.patience + 0.15)
            self.level = min(LEVELS - 1, self.level + 1)
            yes = self.noes >= mood["noes"] or chance() < min(0.95, mood["treat"] * (0.5 + self.patience))
            self._next = "treat" if yes else "denied"
            self._enter("countdown" if yes or chance() < mood["trick"] else "denied", t, s)
        elif act == "countdown":
            self._enter(self._next, t, s)
        elif act == "treat":
            if s["surprises"] and s["follow_mouse"] and self._long == 1.0 and chance() < GAMBLE:
                self._enter("gamble", t, s)
            else:
                self._enter("rest", t, s, "over")
        elif act == "wheel":
            what, which = self._wheel[-1][1]
            if what == "treat":
                self._tier = which
                self._enter("treat", t, s)
            elif what == "punish":
                self._punish(t, s, which)
            else:
                if what == "perk":
                    self.perks.add(which)
                self._enter("rest", t, s, which)
        elif act == "offer":  # waited
            if s["mood"] == "cruel" and chance() < 0.3:
                self._enter("denied", t, s)
            else:
                self._more = 1
                self._enter("treat", t, s, "waited")
        elif act == "freeze":  # didn't move
            self.patience = min(1.0, self.patience + 0.15)
            if chance() < 0.5:
                self._enter("treat", t, s, "froze")
            else:
                self.perks.add(perk := self.rng.choice(PERKS))
                self._enter("rest", t, s, perk)
        elif act in ("caught", "denied") and chance() < (caught if act == "caught" else denied):
            self._punish(t, s)
        else:  # denied, caught, punished, didn't gamble
            self._enter("rest", t, s, "no_bet" if act == "gamble" else
                        "done" if act == "punish" and self.penalty == "workout" else None)

    def _enter(self, act: str, t: float, s: dict, say: str | None = None) -> None:
        """say: a line of LINES to begin with, instead of the act's own."""
        mood, pace, between = _MOODS[s["mood"]], _PACE[s["pace"]], self.rng.uniform
        self.act, self.since = act, t
        self._ignore = t + GRACE_S if self._hover else t  # already there: a moment to get away
        lasts = {"hello": 4.0, "countdown": 3.0, "denied": 5.0, "caught": 4.0, "rest": between(5, 10) * pace,
                 "wheel": 5.5, "offer": between(8, 13), "freeze": between(6, 9), "gamble": 6.0,
                 "treat": between(*mood["stay"]) * self._long}.get(act)
        if act == "build":
            lasts = between(*mood["build"]) * pace
        elif act == "dare":
            lasts = between(*mood["dare"]) * pace * (1 + 0.15 * self.level) * self._dare_x
            if "short" in self.perks:
                self.perks.discard("short")
                lasts /= 2
            self._dare_x = 1.0
        self.until = t + lasts
        self._line, self._line_at, self._remark_at = "", t, -1e9
        if act == "treat":
            self.score["treats"] += 1
            self.noes = 0
            self._plan = None  # made when it's drawn: it depends on the settings then
        elif act == "denied":
            self.score["denials"] += 1
            self.noes += 1
        elif act == "wheel":
            self._make_wheel(s, mood)
        if act in ("wheel", "offer", "freeze", "gamble"):
            self.score["surprises"] += 1
        self._first = self._pick(say) if say and act == "treat" else ""  # said for a moment before its own line
        if act != "treat" and (say or act in LINES and act != "build"):
            self._say(say or act, t)

    def _punish(self, t: float, s: dict, which: str | None = None, say: str | None = None) -> None:
        can = self._can(s)
        self.penalty = which or self.rng.choices(can, [PUNISHMENTS[k][1] for k in can])[0]
        self.act, self.since, self._extra = "punish", t, 0
        self._lasts = PUNISHMENTS[self.penalty][0] * (1.0 if self.penalty in ("double", "cancelled", "back_to_one")
                                                      else _MOODS[s["mood"]]["hard"])
        if self.penalty == "workout":
            others = [w for w in WORKOUTS if w[0] != self._last_task]
            words, many, each = self.rng.choice([w for w in others if len(w[0]) <= self._room + 1] or others)
            many = round(many * _MOODS[s["mood"]]["hard"] * min(1.5, 1 + 0.25 * self.score["workouts"]))
            self.task, self._last_task, self._lasts = words.format(r=many), words, READY_S + many * each
            self.score["workouts"] += 1
        self.until = t + self._lasts
        self.score["punished"] += 1
        self.streak = 0
        if self.penalty == "double":
            self._dare_x = 2.0
        elif self.penalty == "cancelled":
            self._cancelled = True
        elif self.penalty == "back_to_one":
            self.level = 0
        self._first = self._pick(say) if say else ""
        self._say(self.penalty, t)

    @staticmethod
    def _can(s: dict) -> list:
        """The punishments that can come by chance."""
        return [k for k, (_, often, *_) in PUNISHMENTS.items() if often and (s["follow_mouse"] or k != "sorry")]

    def _make_wheel(self, s: dict, mood: dict) -> None:
        """The names it passes, slower and slower, and where it stops."""
        top = self._top(s, self._o)
        good = [("HEARTS", ("treat", 0))] if top < 0 else [("A GLIMPSE", ("treat", 0)), ("A TREAT", ("treat", None))]
        if top > 0:
            good.append(("THE BIG ONE", ("treat", top)))
        good += [("A FREE PASS", ("perk", "pass")), ("A SHORT DARE", ("perk", "short")), ("GOOD LUCK", ("perk", "luck"))]
        bad = [("NOTHING", ("none", "nothing"))]
        if s["punish"] != "never":
            bad += [(PUNISHMENTS[k][2], ("punish", k)) for k in self.rng.sample(self._can(s), mood["bad"] - 1)]
        names = good + bad
        self.rng.shuffle(names)  # it stops on the last one; before that, twice round
        self._wheel = (names * 3)[-2 * len(names) - 1:]

    def _say(self, what, t: float) -> None:
        self._line, self._line_at = self._pick(what), t

    def _pick(self, what) -> str:
        """A line that fits and wasn't said lately, or else one of those it's longest ago for. what: a key of LINES, or
        (key, number)."""
        lines = LINES[what[0]][what[1]] if isinstance(what, tuple) else LINES[what]
        lines = [x for x in lines if len(x.format(n=99)) <= self._room] or lines
        fresh = [x for x in lines if x not in self._recent] or sorted(lines, key=self._recent.index)[:-(-len(lines) // 2)]
        line = self.rng.choice(fresh)
        self._recent = [*(x for x in self._recent if x != line), line][-100:]
        return line

    def _reaching(self, t: float, seen: list) -> tuple[bool, bool]:
        """Whether the mouse is on a censor, and whether it's reaching: not just parked there."""
        at = self._mouse()
        if self._at is None or max(abs(at[0] - self._at[0]), abs(at[1] - self._at[1])) >= NUDGE:
            if self._at is not None:
                self._moved = t
            self._at = at
        there = any(m.on(*at) if m.on is not None else any(x <= at[0] < x + w and y <= at[1] < y + h for x, y, w, h in m.areas)
                    for m in seen if m.areas)
        # lying still where a censor came up: no reaching. (Reached and stayed there: it is)
        return there, there and (t - self._moved <= MOVED_S or self._hover > 0)

    # --- what that looks like
    def _dress(self, t: float, s: dict, o: dict) -> dict:
        act, k, glow = self.act, t - self.since, _GLOW[self.level]
        left = max(1, int(self.until - t + 0.999))
        look, say, follow = {}, "", {}
        if self._follows(s, o):
            follow = {"intensity": self._strength(o, self._step_at)}
            o = dict(o, **follow)
        if act == "hello":
            look, say = {"edge": "glow", "edge_width": 8, "edge_color": glow}, self._line
        elif act == "build":
            look = {"edge": "beat", "edge_width": 8 + 2 * self.level, "edge_color": glow,
                    "pulse_period_s": _BEAT[self.level]}
            if t - self._line_at > 8.0 or not self._line and k > 2.0:  # 4 s of words, 4 s without
                parts = {p for x in self._seen.values() if t - x.when < GONE_S for p in x.labels}
                own = [p for p in ("breasts", "butts") if set(config.PARTS[p][1]) & parts]
                self._say(self.rng.choice(own) if own and self.rng.random() < 0.3 else ("build", self.level), t)
            say = self._line if t - self._line_at < 4.0 else ""
        elif act == "dare":
            look = {"edge": "line", "edge_width": 5, "edge_color": glow}
            say = self._line if "{n}" not in self._line and k < 2.5 else (
                self._line if "{n}" in self._line else LINES["dare"][0]).format(n=left)
        elif act == "countdown":
            look, say = {"edge": "glow", "edge_width": 14, "edge_color": glow}, str(left)
        elif act == "treat":
            look, say = self._treat(t, s, o)
        elif act == "punish":
            look, say = self._penalty(t, k, left, o)
        elif act in ("denied", "caught"):
            look, say = {"edge": "line", "edge_width": 8, "edge_color": "red", **self._heaviest(o)}, self._line
        elif act == "wheel":  # 4 s of turning, then it stands still
            at = 1 - (1 - min(1.0, k / 4.0)) ** 3
            name = self._wheel[int(at * (len(self._wheel) - 1) + 1e-6)][0]
            look = {"edge": "glow", "edge_width": 12 if k < 4.0 else 20, "edge_color": "#ffd24a"}
            say = f"> {name} <" if k < 4.0 else name
        elif act in ("offer", "gamble"):
            look, say = {"edge": "beat", "edge_width": 14, "edge_color": "#ffd24a", "pulse_period_s": 1.5}, self._line.format(n=left)
        elif act == "freeze":
            look, say = {"edge": "line", "edge_width": 10, "edge_color": "red"}, self._line.format(n=left)
        elif act == "rest":
            say = self._line if self._line and k < 3.0 else ""
        if t - self._remark_at < REMARK_S and act in _FREE:
            say = self._remark
        if t - self._warned < 1.5 and act != "punish":
            say = self._warning
        if act in ("punish", "denied", "caught", "freeze"):  # no chips to click in it
            look["damage"] = False
        if s["words"]:
            look["say"] = say
        return {**follow, **look}

    @staticmethod
    def _heaviest(o: dict) -> dict:
        """Your own style as heavy as it gets (a see-through one shows least at "max" too)."""
        return {} if o.get("style") == "spotlight" else {"intensity": "max"}  # there it's the blur of the rest of the screen

    def _penalty(self, t: float, k: float, left: int, o: dict) -> tuple[dict, str]:
        """The look and the words of a punishment."""
        kind = self.penalty
        look = {"edge": "line", "edge_width": 8, "edge_color": "red", **self._heaviest(o)}
        if o.get("style") != "spotlight":  # (that one hides the rest of the screen too)
            look.update(PUNISHMENTS[kind][3])
        if kind == "spreading":
            look.update(edge_width=min(40, 4 + int(k * 4)), edge_color="black")
        elif kind == "cold":
            look["edge"] = "none"
            return look, self._line if k < 3.0 else ""
        if self._first and k < 2.0:
            return look, self._first
        if kind == "workout":
            waits = k > 3.5 and t - self._moved < MOVED_S and self._extra < WAIT_S
            both = f"{self.task} ({left} S)"
            return look, self._line if waits else both if len(both) <= self._room else self.task
        return look, self._line.format(n=left)

    # --- treats
    def _top(self, s: dict, o: dict) -> int:
        """The highest tier there may be now; -1: nothing may show."""
        if o.get("style") == "spotlight" or self.cfg.get("_escalated"):
            return -1
        return _TOP[s["show"]]

    def _make_treat(self, s: dict, o: dict) -> None:
        """What this treat will be: self._plan, [(when it begins, style or None for your own, tier)]."""
        rng, total, top = self.rng, self.until - self.since, self._top(s, o)
        more, exact, cancelled = self._more, self._tier, self._cancelled
        self._more, self._tier, self._cancelled = 0, None, False
        self._heart = rng.choice(_HEARTS)
        if top < 0 or cancelled:
            self.kind, self._plan, self._top_tier = "hearts", [(0.0, None, -1)], -1
            self._say("no_treat" if cancelled else "treat", self.since)
            if not cancelled and s["surprises"] and rng.random() < 0.3:  # nothing to see, but something to have
                self.perks.add(perk := rng.choice(PERKS))
                self._say(perk, self.since)
            return
        if "luck" in self.perks:
            self.perks.discard("luck")
            more += 1
        # the more you've earned, the likelier the high ones
        merit = self.patience + 0.10 * min(5, self.streak) + 0.05 * self.level
        tier = min(top, int(rng.random() ** (1.5 / (0.4 + merit)) * (top + 1)) + more) if exact is None else min(top, exact)
        jackpot = exact is None and rng.random() < JACKPOT + 0.01 * min(6, self.streak)
        styles = TREATS + (CARD_TREATS if o.get("gpu_drawing") else ())
        if not s["follow_mouse"]:
            styles = tuple(x for x in styles if x not in (*_WIPED, "peek"))  # (they're nothing without it)
        if jackpot:
            tier, kind = top, "plain"
            self.score["jackpots"] += 1
            total = min(25.0, total * 1.8)
        else:
            can = [x for x in KINDS if x != self._last_kind or x == "plain"]
            can = [x for x in can if (x != "still" or s["follow_mouse"]) and (x not in ("climb", "fading") or tier > 0)]
            kind = rng.choices(can, [KINDS[x] for x in can])[0]
        even = [x for x in styles if x in _EVEN and x != self._last_style]
        any_ = [x for x in styles if x != self._last_style]
        if kind in ("climb", "fading"):
            style, steps = rng.choice(even), range(tier + 1) if kind == "climb" else range(tier, -1, -1)
            plan = [(total * n / (tier + 1), style, x) for n, x in enumerate(steps)]
        elif kind == "medley":
            plan = [(total * n / 3, x, tier) for n, x in enumerate(rng.sample([x for x in any_ if x != "almost"], 3))]
        elif kind == "blinks":  # open for a second, shut for a second
            style = rng.choice(even)
            plan = [(float(n), style if n % 2 == 0 else None, tier) for n in range(max(2, int(total)))]
        elif kind == "still":  # (not the ones that need the mouse)
            total *= 2
            plan = [(0.0, rng.choice([x for x in any_ if x not in (*_WIPED, "peek", "shy")]), tier)]
        else:
            plan = [(0.0, rng.choice(any_), tier)]
        if o.get("style") == "curtain" and o.get("gpu_drawing"):  # it's your own that opens
            plan = [(a, x and "curtain", b) for a, x, b in plan] if kind != "medley" else [(0.0, "curtain", tier)]
            kind = "plain" if kind == "medley" else kind
        self.until = self.since + total
        self.kind, self._plan, self._top_tier = "jackpot" if jackpot else kind, plan, tier
        self._last_kind, self._last_style = kind, next(x for _, x, _ in reversed(plan) if x)
        self._treat_from = time.perf_counter()  # (the drawing's clock)
        if self.kind != "plain":
            self._say(self.kind, self.since)
        elif plan[0][1] in LINES:  # it has words of its own
            self._say(plan[0][1], self.since)
        else:
            self._say(("tier", tier), self.since)

    def _treat(self, t: float, s: dict, o: dict) -> tuple[dict, str]:
        """The look and the words of a treat, never more than [tease] show allows at this moment."""
        if self._plan is None:
            self._make_treat(s, o)
        k = t - self.since
        n = max(i for i, step in enumerate(self._plan) if step[0] <= k or i == 0)
        begins, style, tier = self._plan[n]
        look = {"edge": "glow", "edge_width": 20 if self.kind == "jackpot" else 12,
                "edge_color": _MEDAL[self._top_tier] if self._top_tier >= 0 else self._heart}
        first = 1.3 if self._first else 0.0
        said = self._first if k < first else self._line if k < first + (2.5 if self.kind in ("still", "jackpot") else 1.5) else ""
        tier = min(tier, self._top(s, o))  # (turned down in the meantime)
        visible = config.TEASE_VISIBLE
        if tier < 0:
            if o.get("style") not in config.TEASE and o.get("style") != "spotlight":
                look.update(style="hearts", color=self._heart)
        elif style is not None and not (o.get("style") in config.TEASE  # yours shows as much all the time
                                        and visible.get(o.get("intensity"), 0) >= visible[TIERS[tier]]):
            ends = self._plan[n + 1][0] if n + 1 < len(self._plan) else self.until - self.since
            # the pulse settings back to the intensity's own: yours could show more. "almost" gets there just before the end
            look.update(style=style, intensity=TIERS[tier], color="#c2185b", pulse_peak=None, pulse_floor=0.0,
                        pulse_level=None, pulse_from=self._treat_from + begins,
                        pulse_period_s=max(0.5, (ends - begins) / 5.4) if style == "almost" else 3.0)
            if style == "curtain":
                look["opens"] = (self._treat_from + begins, self._treat_from + ends)
        return look, said


def _cursor() -> tuple[int, int]:
    from .gpu_draw import _mouse
    return _mouse()


_making = threading.Lock()


def of(cfg: dict) -> Director:
    """The one director of these settings, shared by every monitor."""
    with _making:
        if "_tease" not in cfg:
            cfg["_tease"] = Director(cfg)
        return cfg["_tease"]
