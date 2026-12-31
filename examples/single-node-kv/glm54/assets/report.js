(function(){
 const body=document.body,menu=document.getElementById('menu'),sidebar=document.getElementById('report-sidebar');
 const close=()=>{body.classList.remove('nav-open');menu.setAttribute('aria-expanded','false');};
 menu.addEventListener('click',()=>{const open=body.classList.toggle('nav-open');menu.setAttribute('aria-expanded',String(open));});
 sidebar.querySelectorAll('a').forEach(a=>a.addEventListener('click',close));
 document.addEventListener('keydown',e=>{if(e.key==='Escape')close();});
 const links=[...sidebar.querySelectorAll('a[href^="#"]')],headings=links.map(a=>document.getElementById(a.hash.slice(1)));
 let scheduled=false;
 function update(){
  scheduled=false;let current=0;
  headings.forEach((h,i)=>{if(h&&h.getBoundingClientRect().top<=150)current=i;});
  links.forEach((a,i)=>{a.classList.toggle('active',i===current);if(i===current)a.setAttribute('aria-current','location');else a.removeAttribute('aria-current');});
  const active=links[current];
  if(active){const r=active.getBoundingClientRect(),s=sidebar.getBoundingClientRect();
   if(r.top<s.top+45)sidebar.scrollTop+=r.top-s.top-45;
   else if(r.bottom>s.bottom-15)sidebar.scrollTop+=r.bottom-s.bottom+15;
  }
 }
 addEventListener('scroll',()=>{if(!scheduled){scheduled=true;requestAnimationFrame(update);}},{passive:true});
 addEventListener('resize',update);update();
})();