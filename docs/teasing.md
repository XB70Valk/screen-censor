# Teasing

[← Main page](../README.md) · [All documentation](README.md)

The teasing director makes the censors play with you instead of always looking the same. It's off by default.
Switch it on in the control panel (click the red dot, then **Teasing**) or its menu, with `[tease] enabled` or with the API's `tease`.

- [A round](#a-round)
- [Treats](#treats)
- [Punishments](#punishments)
- [Workouts, for wiping too much](#workouts-for-wiping-too-much)
- [Following the scene](#following-the-scene)
- [A part left bare](#a-part-left-bare)
- [Surprises](#surprises)
- [Settings](#settings)
- [What it can and can't do](#what-it-can-and-cant-do)

## A round

While something is censored, it goes round and round:

1. **Build-up.** A glow around the censor beats like a heart, and lines come and go on it.
2. **A dare.** "HANDS OFF 15": keep the mouse off the censors until it has counted down.
3. **The answer.** A countdown (3, 2, 1) and then a treat, or a "no". Sometimes the countdown is a bluff.
4. **A short rest**, and the next round starts a level higher (1 to 5): a faster heart, longer dares.

**Reaching for a censor gets you caught**: at once during a dare, after a moment or two in a build-up. The
censors turn as heavy as they get for a few seconds, you lose a level, and treats become less likely. Often a
[punishment](#punishments) follows. What counts is the censor as it's drawn, not the box around it, give or take 4
pixels. A mouse that just lies there while the picture changes under it doesn't count (nor does one that trembles by a
pixel or two), and one that was already there when a dare begins gets a second to leave.

**Patience pays.** Every second without reaching, and every dare you keep, makes a treat more likely, and makes it
show more. After a few noes in a row the next answer is always a yes (2 gentle, 3 playful, 6 cruel).

When nothing has been censored for 3 seconds it waits, and after a minute and a half it starts again from level 1.

## Treats

There are five strengths. The glow around a treat has its colour:

| Strength | Glow | Shows at most |
|---|---|---|
| 1, a glimpse | bronze | a fifth of what's covered |
| 2, a taste | silver | a third |
| 3, a peek | gold | nearly half |
| 4, a good look | pink | 60% |
| 5, the big one | light blue | three quarters |

`show` (tray ▸ Teasing ▸ A treat shows) is the highest you can get: `nothing`, `little` (1), `more` (up to 3), `lots`
(up to 4) or `most` (all five). Within that, luck decides, and patience, your level and the dares you've kept in a row
tip it. These are limits; most treats show a lot less on average.

Each treat uses the [see-through tease styles](look.md#styles), or a curtain that opens, in one of these ways:

- **Plain:** one style for the whole treat. Some need the mouse, and say so.
- **Opening up:** it starts at strength 1 and climbs. **Slipping away:** the other way round.
- **One of each:** three styles, one after another.
- **Don't blink:** open for a second, shut for a second.
- **Move and it's over:** it lasts up to twice as long, until the mouse moves.
- **Jackpot:** rare, longer, and always the highest strength you allow. More likely the more dares you keep in a row.

With `nothing`, a treat is a pattern of hearts that covers as much as before, sometimes with a perk:

- **A free pass:** the next time you're caught is forgiven.
- **A short dare:** the next one takes half as long.
- **Good luck:** the next treat is one strength higher.

If your own style already shows as much as a treat may, the treat is only a glow. If it's `curtain`, every treat opens that one.

## Punishments

They come after being caught, after a "no", and now and then for no reason. They only ever hide more: they use looks that
have nothing of the picture in them, or your own style as heavy as it gets.

| | |
|---|---|
| Lights out, snow, keep out, rejected, wall | black, TV noise, warning tape, a red stamp or red squares for a while |
| Spreading dark | black, with an edge that grows |
| Time out | black, with a countdown. Reaching adds 5 seconds each time (30 at most) |
| Sit still | a countdown that starts again whenever the mouse moves |
| Cold shoulder | not a word and not a glow for a while |
| Double dare | the next dare takes twice as long |
| No next treat | the next treat is only hearts |
| Level one | back to level 1 |

`punish` sets how often: `never`, `sometimes` (half the times you're caught, 15% of the noes, 6% of the rests) or
`often` (90%, 40% and 16%). The mood sets how long they last.

## Workouts, for wiping too much

Some treats are steamed-up glass, or smoke, that you wipe away with the mouse. You get a few seconds of it: 5 gentle, 3.5 playful, 2 cruel. It
only counts while you're wiping, and it's forgotten again four times slower, so it adds up from one treat to the next. At 60% it warns
you ("EASY. NOT TOO MUCH"). After that the censors go black and tell you what to do, with a countdown:

| | |
|---|---|
| Push-ups, sit-ups, lunges, leg raises | 10 to 12 |
| Squats, calf raises | 15 to 20 |
| Jumping jacks, high knees | 25 to 30 |
| Burpees | 5 |
| Plank, wall sit, arms up | 30 to 40 seconds |

- That's for playful. Gentle asks for 0.6 times as much, cruel for 1.7 times. Every further one is a quarter more, up to one and a half
  times, until teasing is switched off or the app closes.
- **The countdown stands still while the mouse moves**: no push-ups with a hand on it. It waits two minutes at most, all in all.
- Unlike the others, it goes on while nothing is censored, so closing the picture doesn't get you out of it.
- On a small censor there's only room for the exercise, without the countdown. The Teasing page of the control panel shows it too.
- It can't see whether you do it. Skip or swap whatever isn't good for you.
- It never comes by chance, always for wiping too much. With `punish` at `never` there are none; with `words` off it's one of the
  other punishments, as it couldn't say what to do.
- It works the same if steam or smoke is your own style, while teasing is on.

## Following the scene

With `follow_scene` on, the censor goes along with what's on the screen: lighter while a scene is calm, heavier when it gets intense.
**It says something every time it goes up or down** (with `words` on).

- **What counts as intense** is which parts show and how much of the picture they fill. Also parts you don't censor count. One bare part
  alone is calm; genitals, or several bare parts large in the picture, are intense. How fast things move, and sound, don't count.
- **Your own intensity is the middle.** There are five steps: two lighter than yours, yours, and two heavier. With `medium` that's all the way from
  `lightest` to `max`; with `max` it can only get lighter.
- It looks at the last few seconds, and changes at most every 10 seconds, in a build-up, a dare or a rest. Treats and punishments keep their own look.
- **Black, white, solid, label and the spotlight don't follow**: their intensity has nothing to do with how much you see. Pixelate, blur, honeycomb
  and the like do.
- In a calm scene it shows **more than your own style** does. Not while [escalation](self-control.md) is on: then it only gets heavier.

## A part left bare

With `uncover` on, now and then one censored part, picked at random, isn't censored for a few seconds. All of it shows, whatever `show` says. Then it's
covered again, and the censor says so ("OOPS. DID IT SLIP?").

- `sometimes` is every 25 to 70 seconds, `often` every 8 to 25, and a little later if something else is going on. It lasts 4 to 6 seconds (gentle),
  2.5 to 4.5 (playful) or 1 to 2 (cruel).
- One part on one monitor at a time. If it's the only one, nothing is covered for that moment. Where another censor reaches over it, that one stays.
- Only in a build-up, a dare or a rest, so never during a punishment, nor while escalation is on, nor with the spotlight. Blocked words
  and hidden faces are never left bare.
- If the picture changes to another one meanwhile, everything's covered at once.
- The part still counts as censored for everything else: the sound stays muted, and [strict mode](self-control.md) works as before.
- When it's covered again, a mouse that's right there gets a second to leave.

## Surprises

About every fourth rest ends in one, never two in a row. `surprises` turns them off.

- **The wheel** spins through treats, perks and punishments and stops at one. **Spin the wheel** in the tray spins it when
  you like, every 3 minutes at most.
- **Touch or wait:** touch the censor for a small treat now, or wait for a better one. (Cruel sometimes lies.)
- **Red light:** don't move the mouse at all until it's over, or you're caught. Keep still for a treat or a perk.
- **Double or nothing:** after a treat. Touch the censor to bet: half the time you get another one, longer and stronger.
- **A gift:** a small treat in the middle of a build-up, just like that.

**Ask nicely** (in the tray) asks for a treat right away. It may give you one, or a dare. Asking again within a minute is
begging: it makes a treat less likely, and may get you punished.

## Settings

| Setting (`[tease]`) | On the Teasing page | |
|---|---|---|
| `enabled` | Tease me | off by default |
| `mood` | Mood | `gentle` (treats come easily, short punishments), `playful` (about half the time, and it bluffs), `cruel` (long waits, mostly no, long punishments) |
| `pace` | Pace | `slow`, `normal`, `fast` |
| `show` | A treat shows | `nothing` (default), `little`, `more`, `lots`, `most` |
| `punish` | Punishments | `never` (no workouts either), `sometimes` (default), `often` |
| `surprises` | Surprises | the wheel, touch or wait, red light, double or nothing, gifts, perks |
| `words` | With words | the lines and the countdowns. Off: no words on the censors at all, also not the [ones picked under Look](look.md#edges-words-and-fading), whether teasing is on or not. Picking words there switches it back on |
| `follow_scene` | Follow the scene | lighter than your own intensity in a calm scene, heavier in an intense one. Off by default |
| `uncover` | Leave a part bare | `never` (default), `sometimes`, `often` |
| `follow_mouse` | Watch the mouse | reaching for a censor gets you caught, and wiping too much gets you a workout. Off: also nothing that needs the mouse |

The words and most of the see-through styles need the graphics card's drawing (`[overlay] gpu_drawing`, on by default).

## What it can and can't do

- **It only changes how censors look**: style, strength, edge and words. What's censored, where, how big and how
  soon stay the same, but for the [part left bare](#a-part-left-bare) if you switch that on.
- **Outside a treat it never shows more than your own style**, only the same or less, unless you switch on
  [following the scene](#following-the-scene) or leaving a part bare.
- **A [style of their own](look.md#a-style-for-each-part) for some parts** stays, but for treats and punishments: those are for all of them.
- **[Chips](look.md#more-life)** can't be broken off during a punishment, a "no", when you're caught, or in red light.
- **Turning `show` down works at once**, also in the middle of a treat.
- **While [escalation](self-control.md) is on, treats show nothing**, whatever `show` says.
- **The settings guard** treats switching it, `follow_scene` or `uncover` on, or raising `show`, in `config.toml` as loosening. Use the tray.
- **While a program controls the app through the [API](../API.md)**, the menu is locked like the others. A
  controller that wants one fixed look should set `tease` to `false`.
- The score (rounds, treats, jackpots, noes, times caught and punished, workouts, dares kept in a row) is shown in the menu and in
  the API's `/status`. It's kept in memory only and is gone when the app closes.
