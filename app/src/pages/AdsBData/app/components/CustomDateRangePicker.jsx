import { useState, useEffect } from 'react';
import { MIN_DB_DATE, getTodayDateStr } from '../lib/flightUtils';
import { useTheme } from '../context/ThemeContext';
import { formatDate } from '../../../../lib/dateFormat'

export default function CustomDateRangePicker({
  startDate,
  endDate,
  onSelectRange,
  onClear,
  label = "Custom Date Range Filter",
  accentColor = "#a855f7"
}) {
  const { isDark } = useTheme();
  const [open, setOpen] = useState(false);
  const [tempStart, setTempStart] = useState(startDate || '');
  const [tempEnd, setTempEnd] = useState(endDate || '');
  const [currentMonth, setCurrentMonth] = useState(() => {
    const [year, month] = getTodayDateStr().split('-').map(Number);
    return new Date(year, month - 1, 1);
  });

  useEffect(() => {
    setTempStart(startDate || '');
    setTempEnd(endDate || '');
  }, [startDate, endDate]);

  const handleApplyPreset = (days) => {
    const [year, month, day] = getTodayDateStr().split('-').map(Number);
    const end = new Date(Date.UTC(year, month - 1, day));
    const start = new Date(end);
    if (days === 1) {
      start.setUTCDate(start.getUTCDate() - 1);
      end.setTime(start.getTime());
    } else if (days > 1) {
      start.setUTCDate(start.getUTCDate() - (days - 1));
    }
    const toYMD = (date) => date.toISOString().slice(0, 10);
    const sStr = toYMD(start) < MIN_DB_DATE ? MIN_DB_DATE : toYMD(start);
    const eStr = toYMD(end);
    setTempStart(sStr);
    setTempEnd(eStr);
    onSelectRange(sStr, eStr);
    setOpen(false);
  };

  const handleDayClick = (dStr) => {
    if (dStr < MIN_DB_DATE || dStr > getTodayDateStr()) return;
    if (!tempStart || (tempStart && tempEnd)) {
      setTempStart(dStr);
      setTempEnd('');
    } else if (tempStart && !tempEnd) {
      if (dStr < tempStart) {
        setTempStart(dStr);
        setTempEnd(tempStart);
      } else {
        setTempEnd(dStr);
      }
    }
  };

  const handleApplyCustom = () => {
    if (tempStart && tempEnd && tempStart > tempEnd) return;
    if (tempStart && tempEnd) {
      onSelectRange(tempStart, tempEnd);
    } else if (tempStart) {
      onSelectRange(tempStart, tempStart);
    }
    setOpen(false);
  };

  const formattedLabel = () => {
    if (startDate && endDate) return `${formatDate(startDate)}  →  ${formatDate(endDate)}`;
    if (startDate) return `From ${formatDate(startDate)}`;
    if (endDate) return `Until ${formatDate(endDate)}`;
    return 'Select Date Range';
  };

  const year = currentMonth.getFullYear();
  const month = currentMonth.getMonth();
  const firstDayIndex = new Date(year, month, 1).getDay();
  const daysInMonth = new Date(year, month + 1, 0).getDate();

  const monthNames = [
    'January', 'February', 'March', 'April', 'May', 'June',
    'July', 'August', 'September', 'October', 'November', 'December'
  ];

  return (
    <div className="relative inline-block w-full">
      {label && (
        <label className={`block text-[9px] font-bold tracking-wider uppercase mb-1 ${isDark ? 'text-zinc-400' : 'text-zinc-500'}`}>
          {label}
        </label>
      )}
      <div className="flex items-center gap-1.5 w-full">
        <button
          type="button"
          onClick={() => setOpen(!open)}
          className={`w-full px-3 py-2 rounded-xl border text-[11px] font-bold flex items-center justify-between transition-all cursor-pointer ${
            startDate || endDate
              ? 'bg-purple-950/50 border-purple-500/60 text-purple-200 shadow-md shadow-purple-500/10'
              : (isDark ? 'bg-zinc-900/90 border-zinc-800 text-zinc-300 hover:border-zinc-700' : 'bg-white border-zinc-300 text-zinc-700 hover:border-zinc-400')
          }`}
        >
          <div className="flex items-center gap-2 truncate">
            <span>📅</span>
            <span className="font-mono">{formattedLabel()}</span>
          </div>
          <span className={`text-[10px] ${isDark ? 'text-zinc-500' : 'text-zinc-400'}`}>{open ? '▲' : '▼'}</span>
        </button>

        {(startDate || endDate) && (
          <button
            type="button"
            onClick={() => {
              setTempStart('');
              setTempEnd('');
              onClear();
            }}
            className={`px-2.5 py-2 rounded-xl border text-[11px] font-bold transition-all cursor-pointer ${isDark ? 'bg-zinc-900 border-zinc-800 text-zinc-400 hover:text-white' : 'bg-white border-zinc-300 text-zinc-500 hover:text-zinc-900'}`}
            title="Clear Date Filter"
          >
            ✕
          </button>
        )}
      </div>

      {open && (
        <div className={`absolute left-0 top-full mt-2 w-80 p-4 rounded-2xl border border-purple-500/40 shadow-2xl z-[999] space-y-3 ${isDark ? 'bg-[#0f0f17]' : 'bg-white'}`}>
          <div className={`flex items-center justify-between border-b pb-2 ${isDark ? 'border-zinc-800/80' : 'border-zinc-200'}`}>
            <span className="text-[10px] font-black tracking-wider text-purple-400 uppercase">
              QUICK DATE PRESETS
            </span>
            <button onClick={() => setOpen(false)} className={`text-[12px] cursor-pointer ${isDark ? 'text-zinc-500 hover:text-white' : 'text-zinc-400 hover:text-zinc-900'}`}>
              ✕
            </button>
          </div>

          {/* Quick presets buttons */}
          <div className="grid grid-cols-3 gap-1.5">
            <button
              onClick={() => handleApplyPreset(0)}
              className={`px-2 py-1.5 rounded-lg border text-[10px] font-bold cursor-pointer ${isDark ? 'bg-zinc-900 border-zinc-800 hover:bg-zinc-800 text-zinc-300' : 'bg-white border-zinc-300 hover:bg-zinc-100 text-zinc-700'}`}
            >
              Today
            </button>
            <button
              onClick={() => handleApplyPreset(1)}
              className={`px-2 py-1.5 rounded-lg border text-[10px] font-bold cursor-pointer ${isDark ? 'bg-zinc-900 border-zinc-800 hover:bg-zinc-800 text-zinc-300' : 'bg-white border-zinc-300 hover:bg-zinc-100 text-zinc-700'}`}
            >
              Yesterday
            </button>
            <button
              onClick={() => handleApplyPreset(7)}
              className={`px-2 py-1.5 rounded-lg border text-[10px] font-bold cursor-pointer ${isDark ? 'bg-zinc-900 border-zinc-800 hover:bg-zinc-800 text-zinc-300' : 'bg-white border-zinc-300 hover:bg-zinc-100 text-zinc-700'}`}
            >
              Last 7 Days
            </button>
            <button
              onClick={() => handleApplyPreset(30)}
              className={`px-2 py-1.5 rounded-lg border text-[10px] font-bold cursor-pointer ${isDark ? 'bg-zinc-900 border-zinc-800 hover:bg-zinc-800 text-zinc-300' : 'bg-white border-zinc-300 hover:bg-zinc-100 text-zinc-700'}`}
            >
              Last 30 Days
            </button>
            <button
              onClick={() => {
                setTempStart('');
                setTempEnd('');
                onSelectRange('', '');
                setOpen(false);
              }}
              className="px-2 py-1.5 rounded-lg bg-purple-900/40 border border-purple-500/40 hover:bg-purple-800/40 text-[10px] font-bold text-purple-300 col-span-2 cursor-pointer"
            >
              All-Time History
            </button>
          </div>

          {/* Month Calendar Grid */}
          <div className={`pt-2 border-t space-y-2 ${isDark ? 'border-zinc-800/80' : 'border-zinc-200'}`}>
            <div className={`flex items-center justify-between text-[11px] font-bold px-1 ${isDark ? 'text-zinc-300' : 'text-zinc-700'}`}>
              <button onClick={() => setCurrentMonth(new Date(year, month - 1, 1))} className={`p-1 cursor-pointer ${isDark ? 'hover:text-white' : 'hover:text-zinc-900'}`}>
                ◀
              </button>
              <span className="font-display">{monthNames[month]} {year}</span>
              <button onClick={() => setCurrentMonth(new Date(year, month + 1, 1))} className={`p-1 cursor-pointer ${isDark ? 'hover:text-white' : 'hover:text-zinc-900'}`}>
                ▶
              </button>
            </div>

            <div className={`grid grid-cols-7 gap-1 text-center text-[10px] font-mono font-bold py-1 ${isDark ? 'text-zinc-500' : 'text-zinc-400'}`}>
              <span>Su</span><span>Mo</span><span>Tu</span><span>We</span><span>Th</span><span>Fr</span><span>Sa</span>
            </div>

            <div className="grid grid-cols-7 gap-1 text-center font-mono text-[11px]">
              {Array.from({ length: firstDayIndex }).map((_, i) => (
                <div key={`empty-${i}`} />
              ))}
              {Array.from({ length: daysInMonth }).map((_, i) => {
                const dayNum = i + 1;
                const dStr = `${year}-${String(month + 1).padStart(2, '0')}-${String(dayNum).padStart(2, '0')}`;
                const todayStr = new Date().toISOString().slice(0, 10);
                const isDisabled = dStr < MIN_DB_DATE || dStr > todayStr;
                const isStart = tempStart === dStr;
                const isEnd = tempEnd === dStr;
                const isInRange = tempStart && tempEnd && dStr >= tempStart && dStr <= tempEnd;

                let btnStyle = isDark ? "bg-zinc-900 text-zinc-300 hover:bg-zinc-800" : "bg-white text-zinc-700 hover:bg-zinc-100 border border-zinc-200";
                if (isDisabled) {
                  btnStyle = isDark ? "bg-zinc-950 text-zinc-700 cursor-not-allowed opacity-40" : "bg-zinc-100 text-zinc-300 cursor-not-allowed opacity-60";
                } else if (isStart || isEnd) {
                  btnStyle = "bg-purple-600 text-white font-black shadow-md shadow-purple-500/30";
                } else if (isInRange) {
                  btnStyle = "bg-purple-950/70 text-purple-200 border border-purple-500/30";
                }

                return (
                  <button
                    key={dStr}
                    type="button"
                    disabled={isDisabled}
                    onClick={() => !isDisabled && handleDayClick(dStr)}
                    className={`py-1.5 rounded-lg transition-all text-[11px] ${btnStyle}`}
                  >
                    {dayNum}
                  </button>
                );
              })}
            </div>
          </div>

          {/* Footer Action Buttons */}
          <div className={`flex items-center justify-between pt-2 border-t ${isDark ? 'border-zinc-800/80' : 'border-zinc-200'}`}>
            <span className={`text-[10px] font-mono ${isDark ? 'text-zinc-500' : 'text-zinc-400'}`}>
              {tempStart && tempEnd ? `${tempStart} to ${tempEnd}` : (tempStart ? `Start: ${tempStart}` : 'Click dates to select')}
            </span>
            <button
              type="button"
              onClick={handleApplyCustom}
              className="px-3.5 py-1.5 rounded-xl bg-purple-600 hover:bg-purple-500 text-white text-[11px] font-bold transition-all shadow-md shadow-purple-500/20 cursor-pointer"
            >
              Apply Range
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
