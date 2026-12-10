// Transform only plain Markdown text nodes. Existing links, URL fragments,
// inline code, and fenced code are distinct AST node types and remain intact.
export function remarkCitations() {
  return tree => transformChildren(tree, false)
}

function transformChildren(parent, insideLink) {
  if (!Array.isArray(parent.children)) return
  const next = []
  for (const child of parent.children) {
    const linked = insideLink || child.type === 'link' || child.type === 'linkReference'
    if (child.type === 'text' && !insideLink) {
      const pattern = /(^|[\s([{])#(\d+)(?=$|[\s).,;:!?}\]])/g
      let last = 0
      let match
      while ((match = pattern.exec(child.value))) {
        const citationStart = match.index + match[1].length
        if (citationStart > last) next.push({ type: 'text', value: child.value.slice(last, citationStart) })
        const label = `#${match[2]}`
        next.push({ type: 'link', url: `#source-${match[2]}`, children: [{ type: 'text', value: label }] })
        last = citationStart + label.length
      }
      if (last < child.value.length) next.push({ type: 'text', value: child.value.slice(last) })
    } else {
      if (!linked) transformChildren(child, false)
      next.push(child)
    }
  }
  parent.children = next
}
