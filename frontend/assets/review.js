const $ = id => document.getElementById(id);
const main = document.querySelector('main');
const icons = {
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
const labels={pending:'Chưa duyệt',pass:'Đạt',fail:'Không đạt'};
const number=n=>n.toLocaleString('vi-VN');
const narrow=window.matchMedia('(max-width:980px)');
main.classList.toggle('collapsed',narrow.matches);
narrow.onchange=()=>main.classList.toggle('collapsed',narrow.matches);
$('showList').onclick=()=>main.classList.toggle('collapsed');
document.querySelector('.work').addEventListener('click',event=>{
  if (narrow.matches && event.target.classList.contains('work')) main.classList.add('collapsed');
});
let scope='sample', offset=0, items=[], total=0, cursor=0, current=null, zoom=100;
let listRun=0, detailRun=0, saving=false, searchTimer, toastTimer, ready=false;
let loadingList=false;
function toast(text) {
  clearTimeout(toastTimer);
  $('toast').textContent=text;
  $('toast').hidden=false;
  toastTimer=setTimeout(()=>$('toast').hidden=true,3400);
}
async function api(path, options) {
  const r=await fetch('/api/'+path,options);
  if (!r.ok) {
    const data=await r.json().catch(()=>({}));
    throw new Error(typeof data.detail==='string'?data.detail:'Không thể tải dữ liệu. Vui lòng thử lại.');
  }
  return r.json();
}
const dirty=()=>current && $('note').value!==current.note;
function leave() {
  return !saving && (!dirty() || confirm('Ghi chú chưa lưu. Bỏ thay đổi và tiếp tục?'));
}
window.addEventListener('beforeunload',e=>{if(dirty()||saving){e.preventDefault();e.returnValue=true;}});
function el(tag,text,cls) {
  const node=document.createElement(tag);
  if(text) node.textContent=text;
  if(cls) node.className=cls;
  return node;
}
function updateButtons() {
  $('prev').disabled=saving || loadingList || !items.length || cursor+offset===0;
  $('next').disabled=saving || loadingList || !items.length || cursor+offset+1>=total;
  $('actions').disabled=saving || !ready;
  $('pass').disabled=!current?.match;
  $('save').disabled=!dirty();
  $('reset').disabled=current?.verdict==='pending';
  $('copy').disabled=!current;
  for (const id of ['sample','all','q','status','nextPage','backPage']) $(id).disabled=saving;
  $('backPage').disabled ||= loadingList || offset===0;
  $('nextPage').disabled ||= loadingList || offset+items.length>=total;
  $('list').inert=loadingList || saving;
}
function renderList() {
  $('list').replaceChildren();
  items.forEach((item,i)=>{
    const b=el('button');
    b.setAttribute('aria-current',String(i===cursor));
    const dot=el('span',null,'dot '+item.verdict);
    dot.title=labels[item.verdict];
    dot.setAttribute('aria-label',labels[item.verdict]);
    if (item.verdict!=='pending') dot.append(icon(item.verdict==='pass'?'check':'close'));
    b.append(dot,el('strong',item.filename),el('small','Tr. '+item.page),el('span',item.excerpt,'excerpt'));
    b.title=item.filename+' · '+labels[item.verdict]+'\n'+item.excerpt;
    b.onclick=()=>{
      if (i!==cursor && leave()) select(i);
      if(narrow.matches) main.classList.add('collapsed');
    };
    $('list').append(b);
  });
  if (!items.length) $('list').append(el('p','Không có đoạn phù hợp.'));
  $('paging').hidden=total<=50;
  $('range').textContent=number(offset+1)+'–'+number(offset+items.length)+' / '+number(total);
  $('position').textContent=items.length?number(offset+cursor+1)+' / '+number(total):'';
  $('total').textContent=number(total)+' đoạn';
  const active=$('list').children[cursor];
  if(active) active.scrollIntoView({block:'nearest'});
  updateButtons();
}
function showDecision(row) {
  $('verdict').textContent=labels[row.verdict];
  $('verdict').className=row.verdict;
  $('note').value=row.note;
  updateButtons();
}
function clearDetail(message){
  current=null;
  ready=false;
  $('paper').hidden=$('detail').hidden=true;
  $('placeholder').hidden=false;
  $('placeholder').textContent=message;
  $('filename').textContent='PDF gốc';
  $('verdict').textContent=$('note').value=$('pageNo').textContent='';
  $('verdict').className='';
  updateButtons();
}
function beginListChange() {
  clearTimeout(searchTimer);
  ++listRun;
  ++detailRun;
  loadingList=true;
  clearDetail('Đang tải danh sách…');
}
async function refresh(start=0,index=0,keep=null) {
  beginListChange();
  const run=++listRun;
  const params=new URLSearchParams({scope,offset:start,status:$('status').value,q:$('q').value});
  try {
    const data=await api('chunks?'+params);
    if (run!==listRun) return;
    loadingList=false;
    if (start>0 && !data.items.length) return refresh(Math.max(0,start-50));
    const count=data.counts;
    const reviewed=(count.pass||0)+(count.fail||0);
    const size=reviewed+(count.pending||0);
    $('progress').max=size||1;
    $('progress').value=reviewed;
    $('progressText').textContent=number(reviewed)+' / '+number(size)+' đã duyệt';
    $('progressText').title=(count.pass||0)+' đạt · '+(count.fail||0)+' không đạt';
    $('errors').hidden=!data.errors;
    $('errors').textContent=data.errors+' trang lỗi';
    items=data.items; total=data.total; offset=start;
    if (!items.length) {
      cursor=0;
      renderList();
      clearDetail('Không có đoạn phù hợp với bộ lọc.');
      return;
    }
    const slot=items.findIndex(item=>item.raw_id===keep);
    await select(slot>=0?slot:Math.min(index,items.length-1));
  } catch(e) {
    if(run===listRun) {
      loadingList=false;
      items=[];total=0;
      renderList();clearDetail(e.message);
    }
  }
}
function centerMark() {
  const box=$('marks').firstElementChild;
  const viewer=$('viewer');
  viewer.scrollTop=box ? Math.max(0,box.offsetTop+$('paper').offsetTop-viewer.clientHeight*.29):0;
  viewer.scrollLeft=box ? Math.max(0,box.offsetLeft-45):0;
}
function setZoom(value) {
  zoom=Math.max(35,Math.min(300,Math.round(value)));
  $('paper').style.width=zoom+'%';
  $('zoom').textContent=zoom+'%';
  centerMark();
}
function metadata(row) {
  $('meta').replaceChildren();
  function add(name,value) {
    const p=el('p');p.append(el('b',name),document.createTextNode(value));$('meta').append(p);
  }
  add('Định danh đoạn',row.paragraph_id+' · #'+(row.chunk_index+1));
  add('SHA-256 của PDF',row.sha256);
  add('Ngữ cảnh bổ sung',row.context||'Không có');
  row.parts.forEach(part=>add('Đoạn con '+(part.part_index+1)+' · ['+part.start_char+', '+part.end_char+')',part.text));
}
async function select(index) {
  cursor=index;
  const run=++detailRun;
  const item=items[index], url='chunks/'+item.raw_id;
  renderList();
  clearDetail('Đang mở trang PDF…');
  try {
    const row=await api(url);
    if(run!==detailRun) return;
    const img=new Image();
    img.alt='Trang '+row.page+' của '+row.filename;
    img.id='pdf';
    img.src='/api/'+url+'/page';
    await img.decode();
    if (run!==detailRun) return;
    current=row;
    $('filename').textContent=row.filename;
    $('filename').title=row.filename;
    $('pageNo').textContent='Tr. '+row.page+' / '+row.page_count;
    $('pdf').replaceWith(img);
    $('marks').replaceChildren();
    for(const [x,y,w,h] of row.boxes){
      const box=el('span');
      Object.assign(box.style,{left:x*100+'%',top:y*100+'%',width:w*100+'%',height:h*100+'%'});
      $('marks').append(box);
    }
    $('placeholder').hidden=true;
    $('paper').hidden=$('detail').hidden=false;
    $('match').replaceChildren(icon(row.match?'verified':'close'),row.match?'Khớp nguyên văn':'Sai lệch văn bản');
    $('match').className=row.match?'badge':'badge fail';
    $('heading').textContent=[row.article,row.clause&&'Khoản '+row.clause,row.point&&'Điểm '+row.point]
      .filter(Boolean).join(' · ')||'Đoạn '+(row.chunk_index+1);
    $('raw').textContent=row.text;
    $('offset').textContent='['+row.start_char+', '+row.end_char+')';
    $('length').textContent=(row.end_char-row.start_char)+' ký tự';
    $('partCount').textContent=row.parts.length;
    $('alert').hidden=row.boxes.length>0;
    $('alert').textContent=row.match?'Không xác định được vùng đánh dấu trên PDF.':'Nội dung khác với trang gốc. Hãy ghi nhận lỗi.';
    metadata(row);
    $('mapping').open=false;
    $('detail').scrollTop=0;
    setZoom(zoom);
    ready=true;
    showDecision(row);
  } catch(e) {
    if(run===detailRun) clearDetail(e.name==='EncodingError'?'Không thể hiển thị trang PDF.':e.message);
  }
}
async function save(verdict) {
  if(!current || saving || !ready) return;
  saving=true;
  updateButtons();
  try {
    const result=await api('chunks/'+current.raw_id,{
      method:'PUT',headers:{'X-Review':'local','Content-Type':'application/json'},
      body:JSON.stringify({verdict,note:$('note').value,revision:current.revision})
    });
    Object.assign(current,result);
    toast('Đã lưu · '+labels[verdict]);
    await refresh(offset,cursor,current.raw_id);
  } catch(e) {toast(e.message);}
  finally {saving=false;updateButtons();}
}
function move(step) {
  if(loadingList || !leave()) return;
  const i=cursor+step;
  if(i>=0&&i<items.length) select(i);
  else if(i<0&&offset>0) refresh(offset-50,49);
  else if(i>=items.length&&offset+i<total) refresh(offset+50);
}
$('prev').onclick=()=>move(-1);
$('next').onclick=()=>move(1);
$('backPage').onclick=()=>leave()&&refresh(offset-50);
$('nextPage').onclick=()=>leave()&&refresh(offset+50);
$('pass').onclick=()=>save('pass');
$('fail').onclick=()=>save('fail');
$('reset').onclick=()=>save('pending');
$('note').oninput=updateButtons;
$('save').onclick=()=>save(current.verdict);
$('copy').onclick=async()=>{
  try {await navigator.clipboard.writeText(current.text);toast('Đã sao chép nguyên văn');}
  catch {toast('Không thể truy cập bảng nhớ tạm.');}
};
$('smaller').onclick=()=>setZoom(zoom-15);
$('larger').onclick=()=>setZoom(zoom+15);
$('zoom').onclick=()=>setZoom(100);
$('fit').onclick=()=>{
  if(!ready) return;
  const img=$('pdf'), parent=$('viewer');
  setZoom(Math.min(100,zoom*(parent.clientHeight-42)/img.clientHeight));
};
$('highlight').onclick=()=>{
  $('marks').hidden=!$('marks').hidden;
  $('highlight').setAttribute('aria-pressed',String(!$('marks').hidden));
  if(!$('marks').hidden) centerMark();
};
for (const id of ['sample','all']) $(id).onclick=()=>{
  if(!leave()) return;
  scope=id;
  for(const opt of ['sample','all']) $(opt).setAttribute('aria-pressed',String(id===opt));
  $('q').value=previousQuery=''; $('status').value=previousStatus='any';
  refresh();
};
let previousStatus='any', previousQuery='';
$('status').onchange=()=>{
  if(!leave()) {$('status').value=previousStatus;return;}
  previousStatus=$('status').value;
  refresh();
};
$('q').oninput=()=>{
  if(!leave()) {$('q').value=previousQuery;return;}
  previousQuery=$('q').value;
  beginListChange();
  searchTimer=setTimeout(()=>refresh(),280);
};
$('errors').onclick=async()=>{
  try {
    const rows=await api('errors');
    $('errorList').replaceChildren(...rows.map(r=>el('p',r.filename+' · '+(r.page?'Trang '+r.page:'Toàn tệp')+' · '+r.reason)));
    $('errorDialog').showModal();
  } catch(e) {toast(e.message);}
};
$('closeDialog').onclick=()=>$('errorDialog').close();
document.addEventListener('keydown',e=>{
  if(e.target.matches('input,textarea,select')||$('errorDialog').open||e.altKey||e.ctrlKey||e.metaKey) return;
  if(e.key==='ArrowLeft'||e.key==='ArrowRight') {
    e.preventDefault();
    move(e.key==='ArrowLeft'?-1:1);
  }
});
refresh();
