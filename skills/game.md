# Skill: game
Use for playable games (arcade, puzzle, runner, shooter, board).
- Core loop first: start screen -> play -> score -> game over -> restart,
  all reachable by touch. First screen shows title + big Play button.
- Controls: large touch targets (>=48px), pointer events, prevent scroll/
  zoom during play (touch-action:none). Keyboard as bonus, never required.
- Game feel: hit feedback (flash/shake/particles), score popups, speed
  ramps gradually, forgiving hitboxes (smaller than sprite).
- Sprites drawn with shapes+shading or emoji-free vector paths; distinct
  silhouettes per entity type; background has layers/parallax, not flat.
- HUD: score, lives/health, pause; never covering the play area center.
- State machine explicit: menu/playing/paused/over; pause on visibility
  change; requestAnimationFrame with delta time, cap dt.
- Difficulty/economy numbers concrete and balanced: early success in
  seconds, first upgrade/reward within 1-2 runs, no millions inflation.
- Sound optional WebAudio beeps with mute; never autoplay-blocked crash.
Forbidden: unplayable first frame, tiny buttons, instant death, score
that never changes, game over with no restart.
