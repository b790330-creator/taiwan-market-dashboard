
// 101張圖鑑：前100張由三款遊戲完成時抽未收集卡，集滿100解鎖第101張
window.CARDS101=(()=>{const cats=[['星曜','✨'],['銀河','🌌'],['星雲','☁️'],['流星','☄️'],['月光','🌙'],['太陽','☀️'],['股市','📈'],['暴富','💰'],['破產','💸'],['成就','🏆']];const suf=['初星','微光','閃耀','璀璨','永恆','傳說','王者','至尊','無雙','巔峰'];const all=[];cats.forEach(c=>suf.forEach(s=>all.push({name:c[0]+s,icon:c[1],cat:c[0]})));
const owned=()=>{try{return JSON.parse(localStorage.getItem('cards101')||'[]')}catch(e){return[]}};
function grant(){let o=owned();let rest=all.map((c,i)=>i).filter(i=>!o.includes(i));if(!rest.length)return null;let id=rest[Math.floor(Math.random()*rest.length)];o.push(id);localStorage.setItem('cards101',JSON.stringify(o));let d=document.createElement('div');d.textContent='🃏 圖鑑抽卡：No.'+(id+1)+' '+all[id].name+'（'+o.length+'/100）'+(o.length>=100?' 🎉 已集滿100張，第101張解鎖！':'');d.style.cssText='position:fixed;left:12px;right:12px;bottom:16px;z-index:99;background:#1b1040;color:#ffe9b8;border:1px solid #ffd27a;border-radius:14px;padding:12px;text-align:center;font-weight:800;box-shadow:0 8px 30px #000a';document.body.appendChild(d);setTimeout(()=>d.remove(),4500);return all[id]}
return{all,owned,grant}})();
