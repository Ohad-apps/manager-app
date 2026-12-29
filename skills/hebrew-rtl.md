# Skill: hebrew-rtl
Use whenever the request/UI is Hebrew.
- <html dir="rtl" lang="he">, text-align right by default; numbers, units
  and Latin names wrapped so they do not flip (dir="ltr" span or bidi marks).
- Layout mirrors: primary action reachable, back arrow points right,
  sliders fill from right, progress grows right-to-left.
- Font stack with Hebrew support (system-ui, "Segoe UI", Arial); line-height
  >=1.5 for body; headings short. No letter-spacing on Hebrew.
- Dates/numbers Israeli format; currency ₪ after number in RTL text.
- Mixed strings tested mentally: "אוכלוסייה: 73" and "מהירות x2" must
  render in that order. Canvas text: ctx.direction='rtl', textAlign right.
Forbidden: dir=ltr shell with Hebrew text, centered long paragraphs,
English placeholder labels in a Hebrew UI.
