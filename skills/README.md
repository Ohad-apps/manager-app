# Genre skill library
Instruction/example packs loaded SELECTIVELY per request type: only the
relevant genre skill (+ hebrew-rtl when Hebrew) goes into designer and
builder prompts, together with registry lessons. The model has a large
(~1M) context, but we load selectively anyway: irrelevant packs dilute
attention and cost requests. Researcher spec records the chosen genre;
selection is keyword-based before the parallel researcher/designer stage
so the designer gets the pack too.
Packs: canvas-simulation, game, dashboard, form-tool, hebrew-rtl.
