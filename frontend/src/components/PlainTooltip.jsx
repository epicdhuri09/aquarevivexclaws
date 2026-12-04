import { DefaultTooltipContent } from 'recharts'

// The original recharts tooltip, unchanged, with one plain-English line underneath.
// Use as <Tooltip ...originalProps content={(props) => <PlainTooltip {...props} text={(point, props) => '...'} />} />
export default function PlainTooltip({ text, ...props }) {
  const point = props.active && props.payload?.[0]?.payload
  if (!point) return null
  const extra = text(point, props)
  return (
    <div className="tip-plain-wrap">
      <DefaultTooltipContent {...props} />
      {extra && <div className="tip-plain">{extra}</div>}
    </div>
  )
}
