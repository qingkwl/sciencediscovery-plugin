import {Report} from "./Report";
import {Replay} from "./Replay";
import {createRoot} from "react-dom/client";
import {useState,useRef,useEffect} from "react";
import {DocumentPreview} from "./views/DocumentPreview";
import {JsonDocument} from "./JsonDocument";
import "./styles/tokens.css";
import "./styles/workspace.css";
import "./styles/conversation.css";
import "./styles/design.css";
import "./reader.css";
import {inspect} from "./Evidence";
import {ReaderFontControls,readerFontStyle,setInitialReaderFontSize,useReaderFontSize} from "./ReaderFontControls";
import {isReaderShortcut,isTypingTarget} from "./reader-font";
function safeName(name:string){
 const base=name.split(/[\\/]/).pop()!.replace(/[^a-zA-Z0-9._一-龥-]/g,"_").slice(-110);
 return /\.(md|txt|json|csv|tsv|pdb|cif|mmcif|ent|mol|mol2|sdf|xyz|pqr)$/i.test(base)?base:base+".txt";
}
const initial=JSON.parse(document.getElementById("data")!.textContent!);
setInitialReaderFontSize(initial.readerFont);
// Only expose the three named sources bound to a verified experiment.
function Viewer(){
 const [raw,setRaw]=useState(false),[file,setFile]=useState(initial),[err,error]=useState("");
 const [pack,setPack]=useState(null);
 const [fixed,setFixed]=useState(false);
 const fontSize=useReaderFontSize();
 const textDoc=!!(file.content&&!file.dataUrl&&!file.report);
 const selectDoc=(doc)=>{setRaw(false);setFile({name:doc.name,report:doc.report,content:new TextDecoder().decode(doc.bytes)})};
 const experimentCode=file===initial && initial.experimentSource===true &&
   ["baseline.py","candidate.py","evaluate.py"].includes(file.name);
 const pick=useRef(null);
 const firstReport=useRef(true);
 const toggleSource=()=>{firstReport.current=false;setRaw(!raw)};
 const generation=useRef(0);
 useEffect(()=>{
   const onKey=(e:KeyboardEvent)=>{
     if(fixed&&e.key==="Escape"){setFixed(false);return}
     if(isReaderShortcut(e)&&!isTypingTarget(e.target)){setFixed(v=>!v)}
   };
   window.addEventListener("keydown",onKey);
   return ()=>window.removeEventListener("keydown",onKey);
 },[fixed]);
 async function load(f){
   if(!f)return;
   const request=++generation.current;
   // A previous file must not be readable or downloadable as the new one.
   setPack(null);setFile({name:"",content:""});setRaw(false);error("");
   if(f.size>20*1024*1024){error("请打开 20 MB 以内的文件。");return}
   // Extension-first dispatch, case-insensitive, query string not part of it
   // (upstream preview-kind.ts): a picture or a PDF is read as bytes.
   const ext=f.name.split(/[?#]/,1)[0].toLowerCase().match(/\.([a-z0-9]+)$/)?.[1]??"";
   const binary=/(png|jpe?g|gif|webp|bmp|svg|avif|ico|tiff?|pdf|xlsx)$/.test(ext);
   if(!binary&&!/(pdb|ent|cif|mcif|mmcif|pqr|sdf|mol2?|xyz|md|markdown|json|csv|tsv|py|pyw|txt|html?|log|sdresearch)$/.test(ext)){error("暂不支持这种格式。");return}
   try{
     if(ext==="sdresearch"){
       const data=await inspect(f);
       if(request!==generation.current)return;
       setPack({...data,key:request});selectDoc(data.docs[0]);return;
     }
     if(binary){
       const dataUrl=await new Promise<string>((resolve,reject)=>{
         const reader=new FileReader();
         reader.onload=()=>resolve(String(reader.result));
         reader.onerror=reader.onabort=()=>reject();
         reader.readAsDataURL(f);
       });
       if(request===generation.current)setFile({name:f.name,dataUrl});
     }else{
       const content=await f.text();
       if(request===generation.current)setFile({name:f.name,content});
     }
   }catch{
     if(request===generation.current)error("文件读取或校验失败，请检查格式与大小。研究包解压后上限 32 MB。");
   }
 }
 const slot={label:file.name,path:file.name,loading:false,content:file.content,mediaType:file.mimeType,dataUrl:file.dataUrl};
 // Extension dispatch decides the JSON table the same way the plugin's
 // preview-kind does: a .json name (or JSON media type) is tabular first.
 const jsonDoc=!!(file.content&&!file.dataUrl&&!file.report&&/\.json$/i.test(file.name)||(typeof file.mimeType==="string"&&/json/i.test(file.mimeType)&&file.content&&!file.dataUrl&&!file.report));
 const open=()=>pick.current.click();
 return <main className={fixed?"is-fixed":""} onDragOver={e=>e.preventDefault()} onDrop={e=>{e.preventDefault();load(e.dataTransfer.files[0])}} style={fixed&&textDoc?readerFontStyle(fontSize):undefined}>
 <input hidden ref={pick} type="file" accept=".pdb,.cif,.mmcif,.mcif,.ent,.mol,.mol2,.sdf,.xyz,.pqr,.md,.markdown,.csv,.tsv,.py,.json,.txt,.html,.htm,.log,.png,.jpg,.jpeg,.gif,.webp,.bmp,.svg,.pdf,.xlsx,.sdresearch" onChange={e=>{load(e.target.files[0]);e.target.value=""}}/>
 <header><strong>{file.name||"结构与文档"}</strong><div><button onClick={open} title="PDB · mmCIF · CIF · SDF · MOL2 · XYZ，单个文件不超过 20 MB">打开本地文件</button>{file.content&&<a download={experimentCode ? file.name : safeName(file.name)} href={"data:text/plain;charset=utf-8,"+encodeURIComponent((file.content.toWellFormed?.()??file.content))}>{experimentCode ? "下载源码 .py" : "下载"}</a>}{file.dataUrl&&<a download={file.name} href={file.dataUrl}>下载</a>}{file.content&&<button onClick={toggleSource}>{raw?"预览":"源文"}</button>}<button aria-pressed={fixed} onClick={()=>setFixed(!fixed)} title="Ctrl/Cmd+Shift+F">{fixed?"退出全屏":"全屏"}</button></div></header>
 {fixed&&textDoc&&<ReaderFontControls/>}
 {pack&&<div className="package"><span>{pack.title}　·　只读</span><select aria-label="研究包文件" onChange={e=>selectDoc(pack.docs[Number(e.target.value)])} key={pack.key}><option value="0">研究包说明</option>{pack.docs.slice(1).map((doc,i)=><option key={i+1} value={i+1}>{doc.name}</option>)}</select></div>}
 {err&&<p role="alert">{err}</p>}
 <article className="panel-doc">{!file.name?<button onClick={open} className="drop"><strong>拖入结构、文档或研究包</strong><span>PDB · mmCIF · CIF · SDF · MOL2 · XYZ，单个文件不超过 20 MB</span><small>仅在本机显示，不上传到模型</small></button>:raw?<pre>{file.content}</pre>:file.report?<Report key={file.name} slot={slot} snapshot={firstReport.current?file.report:{...file.report,focus:undefined}}/>:jsonDoc?<JsonDocument key={file.name+String(file.content?.length)} content={file.content} notice={file.jsonNotice}/>:<DocumentPreview key={file.name+String(file.content?.length)+String(file.dataUrl?.length)} slot={slot} expanded={true} onExpand={()=>{}}/>}</article></main>
}
createRoot(document.getElementById("root")!).render(initial.mimeType==="application/x-sd-replay" ? <Replay data={JSON.parse(initial.content)}/> : <Viewer/>);
