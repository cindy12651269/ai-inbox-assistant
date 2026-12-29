/** Pixels. Widths are percentages, so the chart fits any screen without scaling its corners. */
const HEIGHT = 120;

/** One bar per day of the month. Plain SVG with no style attribute, which the CSP would refuse.
 * The table under it holds the same numbers. */
export function DayChart({
  days,
  month,
}: {
  days: { day: string; calls: number }[];
  month: string;
}) {
  const most = Math.max(1, ...days.map((d) => d.calls));
  const slot = 100 / days.length;
  return (
    <figure className="mt-3">
      <p aria-hidden="true" className="text-xs text-muted-foreground">
        Most on a day: {most}
      </p>
      <svg
        role="img"
        aria-label={`Model calls per day in ${month}, at most ${most} on a day. The table below has the numbers.`}
        width="100%"
        height={HEIGHT}
        className="mt-1 overflow-hidden"
      >
        <line x1="0" x2="100%" y1="0.5" y2="0.5" className="stroke-border" />
        {days.map(({ day, calls }, i) => {
          // At least 4 px, so that a day with a call is seen beside a busy one.
          const height = calls ? Math.max(4, Math.round((calls / most) * (HEIGHT - 1))) : 0;
          return (
            <g key={day}>
              <title>{`${day}: ${calls}`}</title>
              {/* The whole column answers the pointer, not only the bar. */}
              <rect x={`${i * slot}%`} width={`${slot}%`} height={HEIGHT} fill="transparent" />
              {calls > 0 && (
                // Taller than the chart by the corner's radius, so only the top is rounded.
                <rect
                  x={`${(i + 0.15) * slot}%`}
                  width={`${slot * 0.7}%`}
                  y={HEIGHT - height}
                  height={height + 4}
                  rx="2"
                  fill="#2a78d6"
                />
              )}
            </g>
          );
        })}
        <line x1="0" x2="100%" y1={HEIGHT - 0.5} y2={HEIGHT - 0.5} className="stroke-input" />
      </svg>
      <p aria-hidden="true" className="flex justify-between text-xs text-muted-foreground">
        <span>{days[0].day}</span>
        <span>{days[days.length - 1].day}</span>
      </p>
    </figure>
  );
}
