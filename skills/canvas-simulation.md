# Skill: canvas-simulation
Use for living worlds, evolution, city/ecosystem/agent simulations on canvas.
The canvas scene IS the product. A frame of the canvas alone must look
designed, readable and alive. Frame/UI polish cannot rescue a poor scene.

## Placement: grid first, never random scatter
- Divide the world into a grid (cell 48-72px). Place every building/object
  on grid cells with at least 1 cell gap. Keep a Set of occupied cells;
  placement retries until free. Random x/y without overlap check is banned.
- Reserve road rows/columns between blocks: draw roads first (dark strip,
  dashed center line, crosswalks at intersections), buildings face roads.
- Scale to canvas: compute cols/rows from canvas size; on resize, keep
  world coordinates in grid units and re-derive pixels. Never hardcode px
  positions that break on a 390px phone.

## Drawing buildings/objects: roof + wall + shadow, not labeled boxes
- Each building: ground shadow ellipse offset (3,5) alpha .18; wall rect;
  roof as a lighter trapezoid/parallelogram on top (offset up-left 6px)
  or pitched roof triangle; 2-4 windows (small light rects, lit at night);
  a door. Color by type from a fixed palette, e.g. home #e8b4b8/#c97b84,
  work #9db8d2/#5f7fa6, shop #f2d492/#d9a441, park #a8d5a2.
- Trees: trunk line + 2-3 overlapping green circles. Parks: green cell.
- Labels: only on hover/tap or for a few landmarks; small, with dark
  outline/shadow for contrast. NEVER a text label inside every box.
  Type is communicated by color + shape + legend in the UI panel.

## Characters: distinct people, not blobs
- Person = shadow ellipse, body (rounded rect/capsule 6x10), head circle
  r3.5 skin tone, hair arc. Color body by state/role (going to work blue,
  shopping orange, home gray, hungry red outline). Vary skin/hair/shirt
  from small arrays by id so a crowd is not one color.
- Cap visible agents to what the canvas can show distinctly (phone:
  60-120). More agents = simulate all, draw a sample, show true count.
- Movement: follow roads (grid paths: horizontal then vertical), slight
  per-agent speed/offset so they do not stack into a blob. Separation:
  if two agents overlap, nudge apart.

## Scene composition
- Background: ground color with subtle block variation, not flat beige.
  Day/night: overlay rgba(10,15,40,alpha) by hour + lit windows.
- Weather: rain lines / sun tint, cheap and visible.
- Draw order: ground, roads, parks, shadows, buildings sorted by y,
  agents sorted by y, labels last.
- First frame must already be alive: seed agents mid-journey, stats
  non-zero. Empty canvas on load = failure.

## Short working example (pattern, adapt names/colors)
```js
const CELL=56, occ=new Set(), key=(c,r)=>c+','+r;
function place(cols,rows){for(let i=0;i<200;i++){const c=1+Math.floor(Math.random()*(cols-2)),r=1+Math.floor(Math.random()*(rows-2));
 if(r%3===0)continue; // road rows
 if(!occ.has(key(c,r))){occ.add(key(c,r));return{c,r};}}return null;}
function drawBuilding(ctx,x,y,w,h,wall,roof){
 ctx.fillStyle='rgba(0,0,0,.18)';ctx.beginPath();
 ctx.ellipse(x+w/2+3,y+h+4,w/2,6,0,0,7);ctx.fill();       // shadow
 ctx.fillStyle=wall;ctx.fillRect(x,y,w,h);                  // wall
 ctx.fillStyle=roof;ctx.beginPath();                        // roof
 ctx.moveTo(x-4,y);ctx.lineTo(x+w/2,y-14);ctx.lineTo(x+w+4,y);ctx.closePath();ctx.fill();
 ctx.fillStyle='#fff8d6';                                   // windows
 for(let i=0;i<3;i++)ctx.fillRect(x+8+i*(w-24)/2,y+10,8,10);
 ctx.fillStyle='#5b4636';ctx.fillRect(x+w/2-5,y+h-16,10,16);} // door
function drawPerson(ctx,p){const{x,y,shirt,skin}=p;
 ctx.fillStyle='rgba(0,0,0,.2)';ctx.beginPath();ctx.ellipse(x,y+9,6,2.5,0,0,7);ctx.fill();
 ctx.fillStyle=shirt;ctx.beginPath();ctx.roundRect(x-4,y-2,8,11,4);ctx.fill(); // body
 ctx.fillStyle=skin;ctx.beginPath();ctx.arc(x,y-6,3.6,0,7);ctx.fill();}        // head
```

## Forbidden
- Random placement without overlap check; overlapping buildings.
- fillRect + centered text label as a "building"; one-color circle crowds.
- Hundreds of identical dots; agents stacking into a single blob.
- Flat single-color background with no roads/ground structure.
- Labels covering the scene; stats that never change; dead first frame.
