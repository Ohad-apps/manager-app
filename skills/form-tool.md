# Skill: form-tool
Use for calculators, converters, planners, form/utility tools.
- One job per screen: input -> instant result. Result updates on input,
  no submit button unless saving/sending. Big result, copy/share button.
- Inputs: correct type/inputmode, labels above fields, inline validation
  with specific Hebrew/English message, never alert() for validation.
- Defaults prefilled with a sensible example so first frame shows a result.
- Persist inputs in localStorage; restore on load; reset button.
- Edge cases handled visibly: empty, zero, negative, huge, invalid date.
- Mobile: fields >=48px tall, numeric keyboard for numbers, result sticky
  visible while typing.
Forbidden: dead form with no result, silent NaN/undefined output,
validation that erases user input.
