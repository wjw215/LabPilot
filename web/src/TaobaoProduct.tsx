import {useRef,useState} from 'react'
import './TaobaoProduct.css'

export type ProductMedia={url:string,spec?:string|null,main?:string|null}
type Props={
  media:ProductMedia
  product:{title:string,spec:string,sku:string,shop:string,category:string}
  number:string
  price:string
  busy:boolean
  choose?:()=>void
}

function OriginalLink({url}:{url:string}){
  return <a className="originalLink" href={url} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer">
    淘宝查看<svg aria-hidden="true" width="15" height="15" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <path d="M7 4H4a1 1 0 0 0-1 1v11a1 1 0 0 0 1 1h11a1 1 0 0 0 1-1v-3M10 10l7-7M11 3h6v6"/>
    </svg>
  </a>
}

function Photo({media,title,large=false,onEmpty}:{media:ProductMedia,title:string,large?:boolean,onEmpty?:()=>void}){
  const [index,advance]=useState(0)
  const urls=[...new Set([media.spec,media.main].filter((x):x is string=>!!x))]
  const url=urls[index]
  if(!url)return <span className="noPhoto">暂无图片</span>
  const src=large?url:url+'_160x160.jpg'
  const label=url===media.spec?'规格图':'商品主图'
  return <img key={src} src={src} alt={title+' · '+label} loading={large?'eager':'lazy'}
    decoding="async" referrerPolicy="no-referrer" onError={()=>{advance(index+1);if(index+1>=urls.length)onEmpty?.()}}/>
}

export function TaobaoProduct({product:p,media,number,price,busy,choose}:Props){
  const modal=useRef<HTMLDialogElement>(null)
  const [open,setOpen]=useState(false)
  const [failed,setFailed]=useState(false)
  const enabled=!!(media.spec||media.main)&&!failed
  return <div className="product taobaoProduct">
    <div className="photoSlot">
      <button className="thumbnail" type="button" disabled={!enabled} aria-label={enabled?'放大查看 '+p.title:'暂无商品图片'}
        onClick={()=>{setOpen(true);modal.current?.showModal()}}>
        <Photo media={media} title={p.title} onEmpty={()=>setFailed(true)}/>
      </button>
    </div>
    <div className="itemInfo">
      <div className="itemTitle"><span className="itemNumber">{number}</span>{p.title}</div>
      <div className="itemSpec">{p.spec}</div>
      <small>{[p.shop,p.category].filter(Boolean).join(' · ')}</small>
      <details><summary>商品编号</summary>{p.sku}</details>
    </div>
    <div className="itemActions">
      <b>{price}</b>
      <OriginalLink url={media.url}/>
      {choose&&<button type="button" className="pickSku" onClick={choose} disabled={busy}>选这款</button>}
    </div>
    <dialog ref={modal} className="photoDialog" aria-label="商品图片预览" onClose={()=>setOpen(false)}
      onClick={e=>{if(e.target===e.currentTarget)modal.current?.close()}}>
      {open&&<div>
        <button type="button" autoFocus className="closePhoto" aria-label="关闭图片预览" onClick={()=>modal.current?.close()}>
          <svg aria-hidden="true" width="20" height="20" viewBox="0 0 20 20" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M5 5l10 10M15 5 5 15"/></svg>
        </button>
        <div className="largePhoto"><Photo media={media} title={p.title} large/></div>
        <div className="photoCaption"><strong>{p.title}</strong><div>{p.spec}</div>
          <small>图片仅供参考，实际规格请在淘宝核对。</small><OriginalLink url={media.url}/>
        </div>
      </div>}
    </dialog>
  </div>
}
