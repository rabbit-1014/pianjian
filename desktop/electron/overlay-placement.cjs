'use strict';
const clamp=(n,lo,hi)=>Math.min(Math.max(n,lo),Math.max(lo,hi));
function placeComposer(pet,area,width=360,height=390){
 width=Math.min(width,area.width);height=Math.min(height,area.height);
 const above=pet.y-height-8;
 const y=above>=area.y ? above : pet.y+pet.height+8;
 return {x:Math.round(clamp(pet.x+(pet.width-width)/2,area.x,area.x+area.width-width)),
  y:Math.round(clamp(y,area.y,area.y+area.height-height)),width,height};
}
function characterAnchor(pet){
 const size=132,bottom=16;
 return {x:pet.x+(pet.width-size)/2,y:pet.y+pet.height-bottom-size,width:size,height:size};
}
function dragPosition(pet,point,area){
 return {x:Math.round(clamp(point.x,area.x,area.x+area.width-pet.width)),
  y:Math.round(clamp(point.y,area.y,area.y+area.height-pet.height))};
}
module.exports={placeComposer,dragPosition,characterAnchor};
