const data = window.DATA;
for (const image of document.querySelectorAll('[data-image]')) image.src = data.images[image.dataset.image];
const values = {cold: data.cold_seconds.toFixed(1), frames: data.frames_seconds.toFixed(1), warm: (data.warm_median_seconds * 1000).toFixed(1), cli: data.cli_seconds.toFixed(3)};
for (const item of document.querySelectorAll('[data-value]')) item.textContent = values[item.dataset.value];
const command = `video-to-skill learn "${data.query}" --hud --save codex`;
const scenes = [['intro',0,4],['compare',4,14],['card',14,22],['recall',22,26],['outro',26,30]];
const motions = [];
function motion(selector, keyframes, start, duration) {
  for (const element of document.querySelectorAll(selector)) {
    const animation = element.animate(keyframes, {duration: duration*1000, fill:'both', easing:'cubic-bezier(0.22, 1, 0.36, 1)'});
    animation.pause(); motions.push({animation,start,duration});
  }
}
motion('.intro-copy', [{opacity:0,transform:'translateY(30px)'},{opacity:1,transform:'translateY(0)'}],0,1.2);
motion('.intro-keys', [{opacity:0,transform:'translateY(20px)'},{opacity:1,transform:'translateY(0)'}],.8,1.1);
motion('.windows', [{opacity:0,transform:'translateY(35px) scale(.98)'},{opacity:1,transform:'translateY(0) scale(1)'}],4,1);
for (let i=0;i<3;i++) motion(`[data-status="${i}"]`,[{opacity:0,transform:'translateY(8px)'},{opacity:1,transform:'translateY(0)'}],6+i*1.5,.65);
motion('.first-result, .frame-note',[{opacity:0,transform:'translateY(15px)'},{opacity:1,transform:'translateY(0)'}],10.4,.8);
motion('.hud-display',[{opacity:0,transform:'translateY(20px) scale(.96)'},{opacity:1,transform:'translateY(0) scale(1)'}],14,.9);
motion('#hud-closeup',[{transform:'translateY(0) scale(1)'},{transform:'translateY(-230px) scale(1.025)'}],15,6.4);
motion('.big-number',[{opacity:0,transform:'translateY(22px) scale(.94)'},{opacity:1,transform:'translateY(0) scale(1)'}],22,1.2);
motion('.saved-pill',[{opacity:0},{opacity:1}],22.8,.8);
motion('.bento',[{opacity:0,transform:'translateY(25px) scale(.98)'},{opacity:1,transform:'translateY(0) scale(1)'}],26,.8);
window.seek = (time) => {
  document.querySelector('#hero').style.visibility = time === 'hero' ? 'visible' : 'hidden';
  document.querySelector('#hero').style.opacity = time === 'hero' ? 1 : 0;
  for (const [id,start,end] of scenes) {
    const active = typeof time === 'number' && time >= start && time < end;
    const scene = document.getElementById(id);
    scene.style.visibility = active ? 'visible' : 'hidden';
    scene.style.opacity = active ? Math.min(1,(time-start)/.3) : 0;
  }
  if (time === 'hero') return;
  for (const {animation,start,duration} of motions) animation.currentTime = Math.max(0,Math.min(duration,time-start))*1000;
  document.querySelector('#command').textContent = command.slice(0,Math.max(0,Math.floor((time-4.6)*36)));
  document.querySelector('#cursor').style.opacity = time < 7 ? 1 : 0;
  document.querySelector('#ad').style.opacity = time < 7.5 ? 1 : 0;
  document.querySelector('#ad strong').innerHTML = `${Math.max(1,15-Math.floor(Math.max(0,time-4)*3))}<span>秒</span>`;
  document.querySelector('#scrub-label').style.opacity = time >= 7.5 ? 1 : 0;
  document.querySelector('#playhead').style.left = `${45+30*Math.sin(time*2)}%`;
  const progress = Math.max(0,Math.min(1,(time-4)/10));
  document.querySelector('#quota-fill').style.width = `${100-progress*375/18000*100}%`;
  document.querySelector('#quota-fill').style.background = progress > .65 ? '#ff3b30' : '#28cd41';
};
window.seek(0);
