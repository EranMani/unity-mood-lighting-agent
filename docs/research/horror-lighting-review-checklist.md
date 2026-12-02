# Horror Lighting — Producer/Art-Director Review Checklist
*Research findings to ground qualitative, intent-based horror lighting guidance. Each claim is cited to a real source; items without a source are explicitly flagged as uncited synthesis/industry convention, not invented data.*

---

## 1. The mental model: fear is engineered through *information control*, not darkness alone

A professional reviewer's first question is not "is it dark enough" but **"is light being used to control what the player knows?"**

- Horror is "fundamentally a problem of information control... the designer's job is to keep the gap open: to limit sightlines, restrict knowledge, and deny the player the overview that would let them plan their way to safety." Light is treated as a *metered resource*, not an ambient condition — a flashlight/lantern "carves a narrow, moving cone of the known out of a field of the unknown, and the darkness at its edges is where the player's imagination goes to work." (GameDesign.gg, "Horror Game Design: Engineering Fear and Dread," citing Noël Carroll's philosophy-of-horror work on anticipation/curiosity toward the unknown) [gamedesign.gg/articles/horror-game-design]
- Academic film/game analysis (Bernard Perron, in *Aesthetics of Play*) notes that classic survival-horror fixed cameras "obstruct us intentionally from seeing what danger lies ahead" and convert off-screen space into "an out-of-reach source of dread and danger" — the same principle cinema calls *negative space as threat*. [aestheticsofplay.org/papers/perron2.htm]
- **Reviewer's question:** Does the lighting design create a legible "known" zone and an ambiguous "unknown" edge, or does it just uniformly lower exposure? Uniform dimming fails this test — it removes information without creating a frame around the missing information.

**Producer red flag — "just dim" vs "scary":** A scene reads as merely dim when the darkness has no *shape* — no pools of light the player can retreat to, no specific unlit volumes that register as "withheld" rather than "absent." The craft is building a frame around what's missing, not subtracting luminance uniformly.

---

## 2. Contrast and ratios: horror runs on strong local contrast, not low overall brightness

- Cinematography defines mood and dread through the **key-to-fill ratio** (how much darker the shadow side of a subject/space is than the lit side, measured in stops) and the **key-to-background ratio** (how much the background falls below the key light, which "sets the mood for the viewer and can help a cinematographer shape where they want the audience to focus"). A ratio around 8:1 (~3 stops) is cited as a concrete, filmable example of strong dramatic falloff; low-key dramatic lighting generally keeps backgrounds one or more stops under key. [wanderingdp.com, "Lighting Ratios in Cinematography: A Practical Guide"]
- This directly maps to **chiaroscuro** (Renaissance painting term popularized by Caravaggio/Rembrandt: literally "light-dark," meaning strong, deliberately uneven contrast used for composition) as the explicit visual target for *Until Dawn*'s lighting team: "The challenge for us was to get that same feel as film, to create a level of fear without just darkening everything down." (Martin Gibbins / Supermassive Games lighting lead, interviewed in MCV/Develop, "Creating the Atmosphere of Until Dawn") [mcvuk.com/development-news/creating-the-atmosphere-of-until-dawn]
- **Important engineering/craft caveat from the same interview:** real-time game renderers actively fight chiaroscuro — "if something gets too dark, the engine will try to brighten it and vice versa" (auto-exposure / tone-mapping compensating toward the midtones), so the team had to build custom techniques (screen-space luminance modulation instead of density-based fog/light falloff) specifically to **preserve** hard contrast that the engine's default behavior would otherwise erase. This is a concrete, named failure mode: default auto-exposure/eye-adaptation systems are an active enemy of horror contrast and must be deliberately overridden or clamped. [same source]
- **Reviewer's question:** If I measure stops between the brightest readable surface and the darkest "still legible" shadow in this shot, is there real separation (several stops), or has autoexposure/ambient fill flattened everything into a narrow, mid-gray band? The latter is the single most common cause of horror lighting reading as "flat and dim" rather than "tense."

---

## 3. Color temperature and desaturation: why cold/desaturated reads as horror

- A content analysis of color grading across horror films found consistent, recurring use of **cool-toned, desaturated, low-key color grading** to produce fear/unease responses in audiences — the paper frames cool tones + desaturation + low-key lighting as a coordinated technique set, not three unrelated choices. [International Journal for Multidisciplinary Research (IJFMR), "The Effects of Color Grading on Audience Experience in the Horror Genre," 2024, ijfmr.com/papers/2024/1/13557.pdf]
- Mainstream color-temperature explainers (used in cinematography education, e.g. Backstage Magazine's "Color Temperature in Film, Explained") describe films deliberately pushing toward "desaturated, severe blues, greens, and grays" at the higher end of the Kelvin scale to signal bleakness and anguish — i.e., cold color is used as a direct emotional index, not decoration. [backstage.com/magazine/article/what-is-color-temperature-75608]
- **Synthesis/uncited note (flagged, not sourced to a specific study):** the *common psychological explanation* for why cool/desaturated light reads as threatening — that it mimics low-light/moonlight viewing conditions in which human cone (color) vision degrades and rod-dominant (desaturated, blue-shifted) night vision takes over, so cold-desaturated imagery subconsciously cues "I am in a visually degraded, nocturnal, vulnerable state" — is a widely repeated claim in cinematography-adjacent writing but I could not find a rigorous primary citation for the mechanism itself in this pass. Treat this specific *causal mechanism* as plausible industry lore, not a verified finding, and flag it as such in any derived guidance.
- **Practical craft point for reviewers:** cold/desaturated is a *global grade* decision that should still allow isolated warm practical sources (see §4) — the fear reads strongest when cold ambient is contrasted against small warm pools, not when everything (including practicals) is uniformly cold. *Until Dawn*'s team explicitly built "little fragile pools of warmer light around the characters" (torches) against colder exteriors, and inside, contrasted "theatrical lights, effects and candles" (warm) against "more sterile flashlight beams" (cold) from other characters — using temperature contrast between characters/zones as a storytelling and tension device, not just a single overall grade. [MCV/Develop, Until Dawn interview]

---

## 4. Practical lights vs. scene/ambient lights: what each is *for*

- The *Until Dawn* lighting lead draws an explicit technical and emotional distinction between **ambient/IBL (image-based lighting) probes** — spherical, localized "snapshots" used to light characters consistently across baked environments — and **practical, local sources** (torches, candles, flashlights) used for "fragile pools" of light that characters can carry, lose, or share. He states plainly that *"ambient light is a disaster in Chiaroscuro"* — i.e., broad ambient fill is the direct enemy of the contrast-driven look, so the team deliberately minimized reliance on ambient probes/IBLs and leaned on small, named, localized sources instead. [MCV/Develop, Until Dawn interview]
- **Functional split to carry into guidance:**
  - *Practical/carried lights* (flashlight, lantern, phone screen, glowstick): these are **player-agency-bearing** — they define the "known" cone from §1, are frequently tied to a consumable resource (battery, oil, fuel) which fuses lighting design to the resource-scarcity/fear-economy loop GameDesign.gg describes ("tie that light to a consumable and you have fused information control to the economy of fear") [gamedesign.gg/articles/horror-game-design], and their *color* and *beam shape* become a character/tool the player relates to.
  - *Fixed scene/environment lights* (room fixtures, moonlight through windows, emergency lighting): these **shape the room's geography of threat** — defining where the "safe pools" and "dead zones" are before the player even enters, i.e., authoring the overall tension topology of a space rather than the player's personal visibility.
  - Naughty Dog's lighting team (Vivian Ding, Lead Lighting Artist, GDC 2014, *"In-Game and Cinematic Lighting of The Last of Us"*) treated **bounced/indirect light** from both natural sources and the carried flashlight as a first-class lighting layer — building dedicated systems for "Dominant Directionality" (baked directional/color data for strong exterior light), "Ambient Shadows" (contact shadowing from bounce light onto nearby surfaces), and "Flashlight Bounce Lighting" (using Reflective Shadow Maps so the flashlight generates believable indirect spill, not just a direct cone) specifically because in a world with few light sources, how light *bounces* off nearby surfaces does as much emotional work as the direct beam. [GDC Vault / GAME Watch coverage of Ding's 2014 talk, gdcvault.com/play/1021277; naughtydog.com/blog/2014_naughty_dog_gdc_talks]
- **Reviewer's question:** Is every light in the shot doing a specific job (carried = agency/resource, fixed = room topology, bounce = believability/connective tissue), or is there a generic "fill light" bolted on that exists only to keep the renderer from clipping blacks? The latter is the "ambient is a disaster" failure mode called out above.

---

## 5. Shadow density and direction as a *dread* mechanic, not a visual-quality checkbox

- Shadow's job in horror is to **withhold identity and location**, not just to add visual depth. Perron's academic analysis explicitly connects survival-horror's deliberate framing/shadow choices to **German Expressionist cinema** (where a character's "interior and mental state is mirrored by the environment and its presentation") — shadow shape is treated as psychologically expressive, not just physically accurate. [aestheticsofplay.org/papers/perron2.htm]
- Fog functions as a close cousin of shadow density in recent horror design: Bloober Team's creative director on the *Silent Hill 2* remake states the game's fog is not neutral atmosphere but an externalization of the protagonist's psyche, and that the franchise "frightens us with what we cannot see; we fear the darkness and what lies hidden in the fog" — shadow/fog density is tuned as a narrative-emotional device, explicitly distinct from a purely technical "atmospheric depth cueing" use of fog. [Mateusz Lenart, interviewed by Point'n Think, pointnthink.fr/en/mateusz-lenart-bloober-team]
- **Reviewer's question on direction, not just density:** Does shadow direction create a specific unresolved question (a shape that *could* be a figure, a doorway whose depth can't be read, a shadow that doesn't match a visible object) rather than just generically darkening non-focal areas? Directionless, uniform darkening in corners reads as "unlit," not "menacing" — menace requires a shadow with an implied source or an implied occupant.

---

## 6. Fixed-camera cinematic horror vs. free-camera exploration horror: different lighting jobs

This is one of the clearest, most concretely documented splits in the research.

- **Fixed/cinematic camera lighting** can be authored *per shot*, like film: light a single known viewpoint precisely, use foreground objects to occlude part of the frame, and treat "off-screen space" as a literal, exploitable asset. Perron: fixed cameras let designers "play the role of cinematographer, confining players in dark, claustrophobic interiors with the restricted framing of horror cinema," converting off-screen space into "an out-of-reach source of dread." [aestheticsofplay.org/papers/perron2.htm] A production breakdown of small fixed-camera horror projects echoes this: "lighting can be tuned for a known view rather than expected to survive every possible orbit of the camera... the team is authoring a sequence of views, not merely building a space." [pixelwolf.net, "Fixed vs Free Camera in Horror Games: Design Pros & Cons"]
- **Free/third-or-first-person camera lighting must survive inspection from any angle.** The same source: "the player can turn around... walk a camera close to geometry the developer hoped would remain background dressing... Free cameras give away some directorial control in exchange for player legibility." [pixelwolf.net] This means lighting cannot rely on a single flattering angle or a hidden light source placed just out of a known frame — every light must be justified diegetically from all approach angles, or risk breaking immersion the moment the player looks "the wrong way."
- **Concrete studio solution for the free-camera case:** when Bloober Team moved *Silent Hill 2* from fixed to a free, shoulder camera, they explicitly reworked enemy *behavior*, not just lighting, to recreate the same information-denial that fixed framing used to provide for free — e.g., certain creatures "hide" once out of the player's view cone so that free-camera players still can't simply out-look the threat the way a fixed frame previously prevented by design. Lighting and shadow density were tuned to cover for the loss of camera-authored occlusion. [gamingbible.com, Silent Hill 2 remake developer interview with Maciej Głomb/Mateusz Lenart, and PlayStation Blog JP interview corroborating "the player becomes responsible for looking" dynamic]
- **Naughty Dog's talk draws the same line from a technical lighting-pipeline angle:** Ding's GDC session was explicitly structured around "the essential processes and differences between our in-game lighting and cinematic lighting," i.e., a studio-level acknowledgment that free-camera gameplay lighting and authored-camera cutscene lighting are different disciplines requiring different pipelines (baked "Dominant Directionality" for consistent in-game readability vs. tunable per-shot setups for cinematics). [naughtydog.com/blog/2014_naughty_dog_gdc_talks; GDC Vault session page]
- *Until Dawn*'s team independently reinvented the same split: "we had a pipeline that allowed per-shot lighting set-ups in all parts of the game where player control was limited (traditional cutscenes)... Where player control was in full, during the exploration sections, we used custom lighting rigs that only affected specific characters" — i.e., authored per-shot lighting during fixed/limited-agency moments, rig-based systemic lighting during free exploration. [MCV/Develop, Until Dawn interview]

**Reviewer's checklist item specific to this engine/project (free-camera, explorable 3D scenes):** Because the agent is lighting *explorable* scenes, every light and every shadow-casting setup should be validated as if the camera could orbit to any plausible player-reachable position — a "scary" look that only works from one angle is a fixed-camera technique misapplied to a free-camera context, and should be flagged by the agent/producer as a category error, not merely a bug.

---

## 7. Named failure mode catalogue: why horror lighting reads as "just dim" instead of "scary"

Synthesizing the sourced material above into a reviewer's fault list (each item traced to a cited mechanism, not asserted fresh):

1. **No contrast ratio, only lowered average exposure.** Cause: ambient/global dimming instead of key/fill separation. (§2, wanderingdp.com ratios; MCV Until Dawn interview on engines fighting chiaroscuro)
2. **Ambient fill undoes the local contrast the key light built.** Cause: broad IBL/ambient probes used as a crutch to avoid "pure black" regions. Explicitly named by the Until Dawn lighting lead as *"a disaster in Chiaroscuro."* (§4)
3. **Darkness has no shape** — no legible pools of known space against unknown space, so the player can't register what's being withheld. (§1, GameDesign.gg information-control framing)
4. **Shadow is directionless/generic** rather than implying an occupant, source, or shape — "unlit" reads as technical, not emotional. (§5, Perron's German Expressionism framing)
5. **Lighting authored for one camera angle in a free-camera game**, breaking immediately once the player looks elsewhere — a fixed-camera trick misapplied. (§6, pixelwolf.net)
6. **Color grade is uniformly cold with no warm practical contrast**, flattening the one piece of temperature contrast that reads as "safety vs. threat." (§3–4, Until Dawn warm-pools-vs-cold-flashlight technique)
7. **No metered/resource-tied player light source**, removing the fused light-as-resource/fear-as-economy loop that ties visibility directly to player risk-calculus. (§1/§4, GameDesign.gg on consumable light sources)

---

## 8. What a producer/director is *actually* checking for in review (summary mental model)

Distilled from the above into the review posture itself:

- **Contrast first, brightness second.** Ask for stop-separation between key and shadow, not an absolute lux/brightness target. (§2)
- **Ask what each light's job is.** Carried light = player agency + resource economy. Fixed light = room topology/threat geography. Bounce = believability and connective tissue between the two. A light with no assigned job is a review flag. (§4)
- **Ask whether darkness has a shape and an implied occupant**, not just an absence of light. (§1, §5)
- **Ask whether the look survives the camera the player actually has** — orbit it, don't just approve the authored screenshot, in any free-camera/explorable context. (§6)
- **Ask whether warm and cold are doing contrastive work**, not just "horror = blue grade." (§3–4)
- **Treat the renderer's own exposure/tone-mapping as a potential adversary** that will quietly erase the contrast the lighting was designed to create, and check whether it's been tuned/overridden for this scene. (§2, Until Dawn)

---

## Source list

1. GameDesign.gg — "Horror Game Design: Engineering Fear and Dread" (cites Noël Carroll's philosophy of horror, Jesse Schell's interest curve, Karen Collins on game audio, Bernard Perron on videoludic horror) — https://gamedesign.gg/articles/horror-game-design/
2. GameDesign.gg — "Pacing in Level Design: The Rhythm of Spaces" (intensity-curve framing, relevant to tension/release rhythm that lighting supports) — https://gamedesign.gg/articles/pacing-in-level-design/
3. Bernard Perron, "Sign of a Threat: The Effects of Warning Systems in Survival Horror Games," hosted at Aesthetics of Play — https://www.aestheticsofplay.org/papers/perron2.htm
4. Martin Gibbins (Supermassive Games) interview, "Creating the atmosphere of Until Dawn," MCV/Develop — https://mcvuk.com/development-news/creating-the-atmosphere-of-until-dawn/
5. Vivian Ding (Naughty Dog, Lead Lighting Artist), GDC 2014 talk "In-Game and Cinematic Lighting of The Last of Us" — session page https://www.gdcvault.com/play/1021277/In-Game-and-Cinematic-Lighting ; studio announcement https://www.naughtydog.com/blog/2014_naughty_dog_gdc_talks_and_the_last_of_us_accolades ; Japanese press coverage of the talk content, GAME Watch — https://game.watch.impress.co.jp/docs/news/640861.html
6. Alistair Hope (Creative Assembly), GDC 2015 talk "Building Fear in Alien: Isolation" — https://gdcvault.com/play/1021852/Building-Fear-in-Alien ; coverage: https://www.gamedeveloper.com/audio/video-building-fear-in-i-alien-isolation-i-
7. Mateusz Lenart (Bloober Team, Creative Director), interview on *Silent Hill 2* remake, Point'n Think — https://www.pointnthink.fr/en/mateusz-lenart-bloober-team/ ; corroborating interview, GamingBible — https://www.gamingbible.com/features/silent-hill-2-remake-developer-interview-398071-20240816
8. pixelwolf.net — "Fixed vs Free Camera in Horror Games: Design Pros & Cons" — https://www.pixelwolf.net/blog/fixed-camera-vs-free-camera-small-horror-games-comparison/
9. wanderingdp.com — "Lighting Ratios in Cinematography: A Practical Guide" — https://wanderingdp.com/cinematography/cinematography-school-lighting-ratios-101/
10. International Journal for Multidisciplinary Research (IJFMR) — "The Effects of Color Grading on Audience Experience in the Horror Genre" (2024) — https://www.ijfmr.com/papers/2024/1/13557.pdf
11. Backstage Magazine — "Color Temperature in Film, Explained (With Examples)" — https://www.backstage.com/magazine/article/what-is-color-temperature-75608/
12. Robert Yang (level designer), GDC 2018 Level Design Workshop slides "How To Light A Level" (three-point lighting fundamentals as applied to games) — https://media.gdcvault.com/gdc2018/presentations/Yang_Robert_LevelDesignWorkshop.pdf (slide deck retrieved but not text-extractable in this pass; cited for its documented outline/existence only — treat any specific numeric claim attributed to it as unverified until the deck is read directly)

## Explicitly flagged uncited items (do not treat as sourced facts)
- The rod/cone low-light-vision explanation for *why* cold/desaturated color psychologically reads as threat (§3) — plausible, widely repeated, but no rigorous primary source found in this pass.
- Any specific numeric "rule of thumb" ratio beyond the one directly sourced example (8:1 / ~3 stops key-to-fill in a cited reference frame) should not be presented as an industry-wide standard; the source itself frames ratios as scene-by-scene creative choices, not fixed targets.
