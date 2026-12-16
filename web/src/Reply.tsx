import {memo} from 'react'
import Markdown, {type Components} from 'react-markdown'
import remarkGfm from 'remark-gfm'
import './Reply.css'

// Never fetch remote media or treat model output as trusted HTML.
const elements:Components={
  a:({href,children})=>href&&/^https?:\/\//i.test(href)
    ? <a href={href} target="_blank" rel="noopener noreferrer">{children}</a>
    : <>{children}</>,
  img:({alt})=>alt?<span>{alt}</span>:null,
  table:({children})=><div className="tableScroll"><table>{children}</table></div>,
}
const plugins=[remarkGfm]

export const Reply=memo(function Reply({text}:{text:string}){
  return <div className="markdown">
    <Markdown remarkPlugins={plugins} components={elements} skipHtml>{text}</Markdown>
  </div>
})
