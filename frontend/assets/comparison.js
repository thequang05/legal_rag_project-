const $ = id => document.getElementById(id);
const main = document.querySelector('main');
const icons = {
  help:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0ZM9 9a3 3 0 1 1 4 3l-1 1v1m0 3h.01',
  focus:'M20 12a8 8 0 1 1-16 0 8 8 0 1 1 16 0ZM12 2v5m0 10v5M2 12h5m10 0h5',
  book:'M12 6c-3-2-6-2-10-1v14c4-1 7-1 10 1 3-2 6-2 10-1V5c-4-1-7-1-10 1v14M6 9l2 .4M16 9.4l2-.4',
  download:'M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4',
  search:'M18 10a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0ZM16 16l5 5',
  filter:'M3 7h8m4 0h6M3 17h3m4 0h11M15 7a2 2 0 1 1-4 0 2 2 0 0 1 4 0M10 17a2 2 0 1 1-4 0 2 2 0 0 1 4 0',
  left:'m15 6-6 6 6 6',right:'m9 6 6 6-6 6',down:'m6 9 6 6 6-6',
  panel:'M3 4h18v16H3zM10 4v16M6 8h1m-1 4h1',
  file:'M14 2H5v20h14V7l-5-5zm0 0v6h5M8 12h8m-8 4h6',
  marker:'M4 17 2 21h5l2-2m-5-4 6 5 3-3-6-5zM7 12 17 2l5 5-10 10M14 21h8',
  plus:'M5 12h14M12 5v14',minus:'M5 12h14',
  fit:'M3 9V4h5m8 0h5v5m0 6v5h-5m-8 0H3v-5',
  copy:'M8 8h12v13H8zM4 16V3h11',
  check:'M4 12l5 5L20 6',close:'M6 6l12 12M6 18 18 6',
  verified:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0ZM8 12l3 3 5-6'
};
function icon(name) {
  const ns='http://www.w3.org/2000/svg';
  const svg=document.createElementNS(ns,'svg'), path=document.createElementNS(ns,'path');
  for (const [key,value] of Object.entries({viewBox:'0 0 24 24',width:18,height:18,fill:'none',
    stroke:'currentColor','stroke-width':1.8,'stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':true}))
    svg.setAttribute(key,value);
  path.setAttribute('d',icons[name]);
  svg.append(path);
  return svg;
}
document.querySelectorAll('[data-icon]').forEach(el=>el.append(icon(el.dataset.icon)));

const versions=['v1','v2'];
const names={v1:'V1 tốt hơn',v2:'V2 tốt hơn',equal:'Ngang nhau',neither:'Cả hai lỗi',pending:'Chưa chấm'};
const narrow=window.matchMedia('(max-width:980px)');
main.classList.toggle('collapsed',narrow.matches);
narrow.onchange=()=>main.classList.toggle('collapsed',narrow.matches);
$('showList').onclick=()=>main.classList.toggle('collapsed');
document.querySelector('.work').onclick=e=>{
  if(narrow.matches&&e.target.classList.contains('work')) main.classList.add('collapsed');
};
const el=(tag,text='',cls='')=>{
  const node=document.createElement(tag);
  node.textContent=text;node.className=cls;
  return node;
};
const btn=(text,fn,cls='mini')=>{
  const b=el('button',text,cls);b.onclick=fn;return b;
};
function arrow(dir,fn,disabled,label){
  const b=btn('',fn,'icon');
  b.append(icon(dir));b.disabled=disabled;b.setAttribute('aria-label',label);b.title=label;
  return b;
}
let toastTimer;
function toast(message) {
  clearTimeout(toastTimer);$('toast').hidden=false;$('toast').textContent=message;
  toastTimer=setTimeout(()=>$('toast').hidden=true,3500);
}
function dialog(title,lines) {
  $('topic').textContent=title;
  $('info').replaceChildren(...lines.map(t=>el('p',t)));
  $('dialog').showModal();
}
$('closeDialog').onclick=()=>$('dialog').close();
$('help').onclick=()=>dialog('Cách so sánh',[
  'Mỗi mẫu là một trang PDF. Chọn đoạn ở một phiên bản, phiên bản còn lại sẽ tự tìm đoạn có nhiều ký tự chung nhất trên trang.',
  'V1 màu vàng là đoạn gốc trước khi chia token. V2 màu xanh là đoạn theo cấu trúc, có thể gộp các điểm hoặc nối nhiều trang. Phần trùng nhau có nền vàng và gạch chân xanh.',
  'Bấm tên từng phiên bản bên dưới PDF để bật hoặc tắt đánh dấu. Dùng mũi tên ở mỗi thẻ để xem các đoạn còn lại, kể cả khi không có đoạn tương ứng.',
  'Kiểm tra vị trí, nội dung, ngữ cảnh, nhãn Điều, Khoản, Điểm và phần đã lọc. Chấm cho cả trang sau khi xem các đoạn. Đánh giá so sánh lưu riêng với kết quả chấm từng đoạn của V1.'
]);
async function request(path,options){
  const resp=await fetch('/api/'+path,options);
  const data=await resp.json().catch(()=>null);
  if(!resp.ok||!data) throw Error(typeof data?.detail==='string'?data.detail:'Không thể tải dữ liệu.');
  return data;
}
const decisions=new Map();
const docs=new Map();
const key=r=>r.file_id+'/'+r.page;
let samples=[],visible=[],scope='sample',active=null,data=null,selected={v1:0,v2:0};
let zoom=100,run=0,saving=false,verdict='pending';
const dirty=()=>data&&(verdict!==data.review.verdict||$('note').value!==data.review.note);
const leave=()=>!saving&&(!dirty()||confirm('Bạn chưa lưu đánh giá. Bỏ thay đổi và chuyển trang?'));
window.addEventListener('beforeunload',e=>{if(dirty()||saving){e.preventDefault();e.returnValue=true;}});
const decision=r=>decisions.get(key(r))?.verdict||'pending';
function list(){
  const completed=samples.filter(r=>decision(r)!=='pending').length;
  $('progressText').textContent=completed+' / '+samples.length+' mẫu đã chấm';
  $('progress').max=samples.length||1;$('progress').value=completed;
  $('sample').textContent='Mẫu '+samples.length;
  $('status').hidden=scope==='all';
  const query=$('q').value.toLowerCase().trim();
  visible=(scope==='sample'?samples:[...docs.values()]).filter(r=>{
    const matches=docs.get(r.file_id).filename.toLowerCase().includes(query);
    return matches&&(scope==='all'||$('status').value==='all'||decision(r)===$('status').value);
  });
  $('total').textContent=visible.length+(scope==='all'?' tài liệu':' trang');
  const index=active?visible.findIndex(r=>scope==='all'?r.file_id===active.file_id:key(active)===key(r)):-1;
  $('position').textContent=index<0?'— / '+visible.length:(index+1)+' / '+visible.length;
  $('prev').disabled=index<=0;$('next').disabled=index+1>=visible.length;
  $('prev').onclick=()=>openPage(visible[index-1]);
  $('next').onclick=()=>openPage(visible[index+1]);
  $('list').replaceChildren();
  if(!visible.length) $('list').append(el('p','Không có kết quả.','empty'));
  visible.forEach((r,i)=>{
    const doc=docs.get(r.file_id), state=decision(r);
    const b=btn('',()=>openPage(r),'');
    b.setAttribute('aria-current',String(i===index));
    const reviewed=scope==='sample'&&state!=='pending';
    const dot=el('span','',reviewed?'dot done':'dot pending');
    if(reviewed) dot.append(icon('check'));
    b.append(dot,el('strong',doc.filename),el('small',scope==='sample'?'Tr. '+r.page:doc.page_count+' tr.'));
    if(scope==='sample') b.append(el('span',reviewed?names[state]:r.excerpt,'excerpt'));
    $('list').append(b);
  });
  $('list').children[index]?.scrollIntoView({block:'nearest'});
}
$('q').oninput=list;
$('status').onchange=list;
for(const id of ['sample','all']) $(id).onclick=()=>{
  scope=id;
  for(const t of ['sample','all']) $(t).setAttribute('aria-pressed',String(t===id));
  $('status').value='all';$('q').value='';list();
};
function updateVerdict(next){
  verdict=next;
  document.querySelectorAll('[data-value]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.value===verdict)));
  $('saved').textContent=dirty()?'Chưa lưu':names[verdict];
  $('save').disabled=!dirty();
  $('reset').disabled=verdict==='pending';
}
for(const b of document.querySelectorAll('[data-value]')) b.onclick=()=>updateVerdict(b.dataset.value);
$('reset').onclick=()=>updateVerdict('pending');
$('note').oninput=()=>updateVerdict(verdict);
$('save').onclick=async()=>{
  if(!data||saving) return;
  saving=true;$('actions').disabled=true;
  try {
    const result=await request('pages/'+key(active),{method:'PUT',headers:{'Content-Type':'application/json','X-Review':'local'},
      body:JSON.stringify({snapshot:data.snapshot,revision:data.review.revision,verdict,note:$('note').value})});
    data.review=result;decisions.set(key(active),result);
    updateVerdict(result.verdict);list();toast('Đã lưu đánh giá trang '+active.page);
  } catch(e){toast(e.message);}
  finally {saving=false;$('actions').disabled=false;}
};
function align(version,index) {
  const other=version==='v1'?'v2':'v1';
  selected[version]=index;
  selected[other]=-1;
  const source=data[version][index];
  let best=0;
  if(!source) return;
  data[other].forEach((row,i)=>{
    let score=0;
    for(const a of source.spans) for(const b of row.spans) {
      if(a.page===active.page&&b.page===active.page)
        score+=Math.max(0,Math.min(a.end_char,b.end_char)-Math.max(a.start_char,b.start_char));
    }
    if(score>best){selected[other]=i;best=score;}
  });
}
function card(version) {
  const v1=version==='v1', i=selected[version], rows=data[version], row=rows[i];
  const name=version.toUpperCase(), box=$(version);
  const head=el('div','','bar'),caption=el('div','','caption'),steps=el('div','','switch');
  caption.append(el('b',name,'tag'),v1?'Theo trang':'Theo cấu trúc');
  function choose(step){align(version,i+step);render();}
  steps.append(arrow('left',()=>choose(-1),i<=0,name+' đoạn trước'),
    el('span',(i<0?'—':i+1)+' / '+rows.length),
    arrow('right',()=>choose(1),i>=rows.length-1,name+' đoạn tiếp theo'));
  head.append(caption,steps);
  const content=el('div','','content'),footer=el('div','','meta');
  box.replaceChildren(head,content);
  if(!row) {
    content.append(el('p',rows.length?'Không có đoạn trùng vị trí. Dùng mũi tên để xem các đoạn khác.':'Không có đoạn trích trên trang này.','muted'));
    return;
  }
  const title=[row.article,row.clause&&'Khoản '+row.clause,row.point&&'Điểm '+row.point].filter(Boolean).join(' · ');
  content.append(el('h3',title||row.section||row.chapter||'Chưa có nhãn điều'));
  for(const span of row.spans){
    if(span.page!==active.page){
      content.append(btn('Xem phần nối · Trang '+span.page,()=>openPage({...active,page:span.page},version,row.id),'jump'));
    }
    const p=el('p',span.text,span.page===active.page?'':'muted');
    p.title='Trang '+span.page+' · ['+span.start_char+', '+span.end_char+')';
    content.append(p);
  }
  if(!row.boxes.length) content.append(el('small','Không xác định được vùng đánh dấu.','danger'));
  footer.append(el('span',Array.from(row.text).length+' ký tự · '+(v1?row.parts+' đoạn con':row.token_count+' token')));
  if(row.spans.length>1) footer.append(el('b',' · '+new Set(row.spans.map(s=>s.page)).size+' trang'));
  footer.append(btn('Chi tiết',()=>dialog(name+' · Đoạn '+(row.chunk_index+1),[
    [row.chapter,row.section,title].filter(Boolean).join(' / ')||'Chưa có nhãn cấu trúc',
    'Ngữ cảnh bổ sung\n'+(row.context||'Không có'),
    ...row.spans.map(s=>'Trang '+s.page+' · ['+s.start_char+', '+s.end_char+')\n'+s.text)
  ])));
  box.append(footer);
}
function focus(){
  const mark=$('marks').firstElementChild, view=$('viewer');
  view.scrollTop=mark?Math.max(0,mark.offsetTop+$('paper').offsetTop-view.clientHeight*.26):0;
  view.scrollLeft=mark?Math.max(0,mark.offsetLeft-60):0;
}
function marks(){
  $('marks').replaceChildren();
  if(!data)return;
  for(const v of versions){
    if($('show'+v.toUpperCase()).getAttribute('aria-pressed')!=='true') continue;
    const alone=v==='v2'&&!$('marks').children.length;
    for(const [x,y,w,h] of data[v][selected[v]]?.boxes||[]){
      const box=el('span','',v+(alone?' alone':''));
      Object.assign(box.style,{left:x*100+'%',top:y*100+'%',width:w*100+'%',height:h*100+'%'});
      $('marks').append(box);
    }
  }
  focus();
}
function render(){versions.forEach(card);marks();}
for(const id of ['showV1','showV2']) $(id).onclick=()=>{
  $(id).setAttribute('aria-pressed',String($(id).getAttribute('aria-pressed')!=='true'));marks();
};
$('focus').onclick=focus;
function setZoom(x){
  zoom=Math.min(300,Math.max(50,x));
  $('paper').style.width=zoom+'%';$('zoom').textContent=zoom+'%';focus();
}
$('zoom').onclick=()=>setZoom(100);
$('smaller').onclick=()=>setZoom(zoom-15);
$('larger').onclick=()=>setZoom(zoom+15);
$('removed').onclick=()=>dialog('Phần đã lọc khỏi V2',data.omitted.map(r=>'['+r.start_char+', '+r.end_char+')\n'+r.text));
function jump(page){
  if(!active||!Number.isInteger(page)||page<1||page>docs.get(active.file_id).page_count){
    $('page').value=active?.page||1;return;
  }
  openPage({file_id:active.file_id,page});
}
$('back').onclick=()=>jump(active.page-1);
$('forward').onclick=()=>jump(active.page+1);
$('page').onchange=()=>jump(Number($('page').value));
$('page').onkeydown=e=>{if(e.key==='Enter') e.target.blur();};
async function openPage(row,version='v1',anchor=null){
  if(!row||!leave()){$('page').value=active?.page||1;return;}
  const current=++run;
  if(narrow.matches) main.classList.add('collapsed');
  active={file_id:row.file_id,page:row.page||1};
  const doc=docs.get(active.file_id), url='pages/'+key(active);
  $('filename').textContent=doc.filename;
  $('filename').title=doc.filename;
  $('page').value=active.page;$('page').max=doc.page_count;
  $('pageCount').textContent='/ '+doc.page_count;
  $('back').disabled=active.page===1;$('forward').disabled=active.page===doc.page_count;
  data=null;$('actions').disabled=$('removed').disabled=true;
  $('paper').hidden=true;$('placeholder').hidden=false;$('placeholder').textContent='Đang đối chiếu…';
  $('note').value='';$('saved').textContent='';
  versions.forEach(v=>$(v).replaceChildren());
  list();
  try{
    const img=new Image();img.id='pdf';img.alt=doc.filename+' · Trang '+active.page;img.src='/api/'+url+'/image';
    const [result]=await Promise.all([request(url),img.decode()]);
    if(current!==run) return;
    data=result;
    $('pdf').replaceWith(img);
    $('paper').hidden=false;$('placeholder').hidden=true;
    $('removed').disabled=!data.omitted.length;
    $('removed').textContent='Đã lọc '+data.omitted.length+' dòng';
    $('note').value=data.review.note;decisions.set(key(active),data.review);
    $('actions').disabled=false;
    updateVerdict(data.review.verdict);
    let index=data[version].findIndex(r=>r.id===(anchor||row.raw_id));
    if(index<0){
      version=data.v2.length?'v2':'v1';
      index=data[version].length?0:-1;
    }
    align(version,index);render();list();
  } catch(e) {if(current===run) $('placeholder').textContent=e.message;}
}
request('library').then(response=>{
  for(const doc of response.files) docs.set(doc.file_id,doc);
  for(const d of response.reviews) decisions.set(key(d),d);
  samples=response.sample;
  list();
  openPage(samples.find(r=>decision(r)==='pending')||samples[0]);
}).catch(e=>$('placeholder').textContent=e.message);
