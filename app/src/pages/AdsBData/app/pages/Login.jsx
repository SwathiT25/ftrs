import { useState, useMemo } from 'react';
import { api } from '../lib/api';
import { motion, AnimatePresence } from 'framer-motion';
import { PASSWORD_RULES, getPasswordError } from '../lib/passwordValidator';

// ─── Password-strength indicator ────────────────────────────────────────────
function PasswordStrengthMeter({ password }) {
  const passedRules = PASSWORD_RULES.filter((r) => r.test(password));
  const score = passedRules.length; // 0-5

  const colors = ['#ef4444', '#f97316', '#f59e0b', '#22c55e', '#22c55e'];
  const labels = ['Very Weak', 'Weak', 'Fair', 'Good', 'Strong'];

  if (!password) return null;

  return (
    <div className="mt-2 space-y-1.5">
      <div className="flex gap-1">
        {[0, 1, 2, 3, 4].map((i) => (
          <div
            key={i}
            className="flex-1 h-1 rounded-full transition-all duration-300"
            style={{
              backgroundColor: i < score ? colors[score - 1] : 'rgba(255,255,255,0.08)',
            }}
          />
        ))}
      </div>
      <div className="flex justify-between items-start flex-wrap gap-1">
        <span className="text-[9px] font-bold tracking-wider" style={{ color: score > 0 ? colors[score - 1] : '#555' }}>
          {score > 0 ? labels[score - 1] : 'Enter password'}
        </span>
        <div className="flex flex-wrap gap-1">
          {PASSWORD_RULES.map((r) => (
            <span
              key={r.id}
              className="text-[8px] px-1.5 py-0.5 rounded-full font-medium transition-all"
              style={{
                backgroundColor: r.test(password) ? 'rgba(34,197,94,0.15)' : 'rgba(239,68,68,0.12)',
                color: r.test(password) ? '#4ade80' : '#ef4444',
                border: `1px solid ${r.test(password) ? 'rgba(34,197,94,0.3)' : 'rgba(239,68,68,0.2)'}`,
              }}
            >
              {r.test(password) ? '✓' : '✗'} {r.label}
            </span>
          ))}
        </div>
      </div>
    </div>
  );
}

export default function Login({ onAuthSuccess, sessionExpiredMessage }) {
  const [mode, setMode] = useState('login'); // 'login', 'register', 'forgot'
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [fullName, setFullName] = useState('');
  const [showPw, setShowPw] = useState(false);
  const [showNewPw, setShowNewPw] = useState(false);

  // Phone Number states
  const [phoneCode, setPhoneCode] = useState('+91');
  const [phoneBody, setPhoneBody] = useState('');

  const [error, setError] = useState(null);
  const [successMsg, setSuccessMsg] = useState(null);
  const [loading, setLoading] = useState(false);

  // Live password-error hint (non-blocking, shown on register/forgot)
  const showingPasswordField = mode === 'register' || mode === 'forgot';
  const activePassword = mode === 'forgot' ? newPassword : password;
  const pwError = showingPasswordField ? getPasswordError(activePassword) : null;

  const handleSubmit = async (e) => {
    e.preventDefault();
    setError(null);
    setSuccessMsg(null);
    setLoading(true);

    try {
      if (mode === 'register') {
        if (!email || !password || !fullName || !phoneBody) {
          throw new Error('All fields are mandatory for registration.');
        }
        const pwErr = getPasswordError(password);
        if (pwErr) throw new Error(pwErr);

        // India Phone number check
        const cleanPhone = phoneBody.replace(/\D/g, '');
        if (phoneCode === '+91') {
          if (cleanPhone.length !== 10) {
            throw new Error('Indian phone number must contain exactly 10 digits.');
          }
        } else if (cleanPhone.length < 7) {
          throw new Error('International phone number must contain at least 7 digits.');
        }

        const fullPhone = `${phoneCode} ${cleanPhone}`;

        await api.auth.register(email, password, fullName, fullPhone);
        setSuccessMsg('Registration request submitted! Awaiting administrator approval before access is granted.');
        setMode('login');
      } else if (mode === 'forgot') {
        throw new Error('Password reset is handled by the secure account reset page.');
      } else {
        const user = await api.auth.login(email, password);
        onAuthSuccess(user);
      }
    } catch (err) {
      setError(err.message || 'Authentication request failed');
    } finally {
      setLoading(false);
    }
  };

  // Eye-icon toggle for password fields
  function EyeIcon({ visible }) {
    return visible ? (
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24" />
        <line x1="1" y1="1" x2="23" y2="23" />
      </svg>
    ) : (
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z" />
        <circle cx="12" cy="12" r="3" />
      </svg>
    );
  }

  return (
    <div className="min-h-full w-full flex items-center justify-center bg-[#09090b] relative overflow-hidden font-display text-white">
      {/* Dynamic Radar Background */}
      <div className="absolute inset-0 z-0 pointer-events-none opacity-30">
        <div className="absolute inset-0 bg-[radial-gradient(circle_at_center,rgba(59,130,246,0.08)_0%,transparent_70%)]" />
        <div className="absolute w-[600px] h-[600px] rounded-full border border-blue-500/10 top-1/2 left-1/2 -translate-x-1/2 -translate-y-1/2" />
        <div className="absolute w-[400px] h-[400px] rounded-full border border-blue-500/5 top-1/2 left-1/2 -translate-x-1/2 -translate-y-1/2" />
        <div className="absolute w-[800px] h-[800px] rounded-full border border-blue-500/5 top-1/2 left-1/2 -translate-x-1/2 -translate-y-1/2" />
        <div className="absolute w-full h-[1px] bg-blue-500/5 top-1/2 left-0" />
        <div className="absolute h-full w-[1px] bg-blue-500/5 left-1/2 top-0" />
      </div>

      <motion.div
        initial={{ opacity: 0, y: 20 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.5, ease: [0.16, 1, 0.3, 1] }}
        className="w-full max-w-md mx-4 z-10"
      >
        <div className="bg-[#121214]/90 border border-zinc-800/80 rounded-3xl p-8 backdrop-blur-xl shadow-[0_20px_50px_rgba(0,0,0,0.8)] relative overflow-hidden">
          {/* Subtle top glow line */}
          <div className="absolute top-0 left-0 right-0 h-[2px] bg-gradient-to-r from-transparent via-blue-500/50 to-transparent" />

          <div className="text-center mb-8">
            <div className="inline-flex items-center justify-center p-3.5 bg-blue-950/40 rounded-2xl border border-blue-500/20 mb-3 shadow-[0_0_20px_rgba(59,130,246,0.1)]">
              <svg className="w-8 h-8 text-blue-400" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <path d="M21 16V8a2 2 0 0 1-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z" />
                <polyline points="3.27 6.96 12 12.01 20.73 6.96" />
                <line x1="12" y1="22.08" x2="12" y2="12" />
              </svg>
            </div>
            <h1 className="text-2xl font-black tracking-wider uppercase bg-gradient-to-r from-blue-400 via-indigo-300 to-purple-400 bg-clip-text text-transparent">
              OSINT ADSB FLIGHT TRACKING
            </h1>
            <p className="text-[11px] text-zinc-400 tracking-widest font-mono uppercase mt-1">
              {mode === 'register' && 'Register to join the monitoring network'}
              {mode === 'forgot' && 'Submit password change request for admin validation'}
              {mode === 'login' && 'Authenticate to view secure ADS-B telemetry'}
            </p>
          </div>

          <AnimatePresence mode="wait">
            {sessionExpiredMessage && !error && !successMsg && (
              <motion.div
                initial={{ opacity: 0, height: 0 }}
                animate={{ opacity: 1, height: 'auto' }}
                exit={{ opacity: 0, height: 0 }}
                className="mb-5 overflow-hidden"
              >
                <div className="p-4 rounded-xl bg-purple-950/30 border border-purple-500/40 text-purple-300 text-xs flex items-start gap-2.5 shadow-lg">
                  <span className="text-base select-none mt-0.5">⌛</span>
                  <div className="flex-1 font-medium">{sessionExpiredMessage}</div>
                </div>
              </motion.div>
            )}

            {error && (
              <motion.div
                initial={{ opacity: 0, height: 0 }}
                animate={{ opacity: 1, height: 'auto' }}
                exit={{ opacity: 0, height: 0 }}
                className="mb-5 overflow-hidden"
              >
                <div className="p-4 rounded-xl bg-red-950/20 border border-red-500/30 text-red-400 text-xs flex items-start gap-2.5">
                  <span className="text-base select-none mt-0.5">🚨</span>
                  <div className="flex-1 font-medium">{error}</div>
                </div>
              </motion.div>
            )}

            {successMsg && (
              <motion.div
                initial={{ opacity: 0, height: 0 }}
                animate={{ opacity: 1, height: 'auto' }}
                exit={{ opacity: 0, height: 0 }}
                className="mb-5 overflow-hidden"
              >
                <div className="p-4 rounded-xl bg-amber-950/20 border border-amber-500/30 text-amber-300 text-xs flex items-start gap-2.5">
                  <span className="text-base select-none mt-0.5">⚠️</span>
                  <div className="flex-1 font-medium">{successMsg}</div>
                </div>
              </motion.div>
            )}
          </AnimatePresence>

          <form onSubmit={handleSubmit} className="space-y-4 font-body">
            {mode === 'register' && (
              <>
                <div>
                  <label htmlFor="fullName" className="block text-xs font-semibold text-zinc-400 uppercase tracking-widest mb-1.5">
                    Full Name <span className="text-red-500">*</span>
                  </label>
                  <input
                    id="fullName"
                    type="text"
                    required
                    value={fullName}
                    onChange={(e) => setFullName(e.target.value)}
                    placeholder="John Doe"
                    className="w-full bg-[#18181b] border border-zinc-800 rounded-xl px-4 py-3 text-sm text-white focus:outline-none focus:border-blue-500/60 focus:ring-1 focus:ring-blue-500/30 transition-all placeholder:text-zinc-600"
                  />
                </div>

                <div>
                  <label htmlFor="phoneNumber" className="block text-xs font-semibold text-zinc-400 uppercase tracking-widest mb-1.5">
                    Phone Number <span className="text-red-500">*</span>
                  </label>
                  <div className="flex gap-2">
                    <select
                      value={phoneCode}
                      onChange={(e) => setPhoneCode(e.target.value)}
                      className="bg-[#18181b] border border-zinc-800 rounded-xl px-3 py-3 text-sm text-white focus:outline-none focus:border-blue-500/60"
                    >
                      <option value="+91">+91 (IN)</option>
                      <option value="+1">+1 (US)</option>
                      <option value="+44">+44 (UK)</option>
                      <option value="+971">+971 (AE)</option>
                      <option value="+61">+61 (AU)</option>
                    </select>
                    <input
                      id="phoneNumber"
                      type="tel"
                      required
                      value={phoneBody}
                      onChange={(e) => setPhoneBody(e.target.value)}
                      placeholder={phoneCode === '+91' ? '98765 43210' : '555-123-4567'}
                      className="flex-1 bg-[#18181b] border border-zinc-800 rounded-xl px-4 py-3 text-sm text-white focus:outline-none focus:border-blue-500/60 focus:ring-1 focus:ring-blue-500/30 transition-all placeholder:text-zinc-600"
                    />
                  </div>
                </div>
              </>
            )}

            <div>
              <label htmlFor="email" className="block text-xs font-semibold text-zinc-400 uppercase tracking-widest mb-1.5">
                Email Address <span className="text-red-500">*</span>
              </label>
              <input
                id="email"
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="user@airspace.net"
                className="w-full bg-[#18181b] border border-zinc-800 rounded-xl px-4 py-3 text-sm text-white focus:outline-none focus:border-blue-500/60 focus:ring-1 focus:ring-blue-500/30 transition-all placeholder:text-zinc-600"
              />
            </div>

            {mode !== 'forgot' && (
              <div>
                <div className="flex justify-between items-center mb-1.5">
                  <label htmlFor="password" className="block text-xs font-semibold text-zinc-400 uppercase tracking-widest">
                    Password <span className="text-red-500">*</span>
                  </label>
                  {mode === 'login' && (
                    <a
                      href="/forgot-password"
                      className="text-[10px] font-bold text-blue-400 hover:text-blue-300 transition-colors uppercase tracking-wider cursor-pointer"
                    >
                      Forgot Password?
                    </a>
                  )}
                </div>
                <div className="relative">
                  <input
                    id="password"
                    type={showPw ? 'text' : 'password'}
                    required
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    placeholder={mode === 'register' ? 'Min 8, max 16 chars' : '••••••••••••'}
                    className="w-full bg-[#18181b] border border-zinc-800 rounded-xl px-4 py-3 pr-11 text-sm text-white focus:outline-none focus:border-blue-500/60 focus:ring-1 focus:ring-blue-500/30 transition-all placeholder:text-zinc-600"
                  />
                  <button
                    type="button"
                    tabIndex={-1}
                    onClick={() => setShowPw((v) => !v)}
                    className="absolute right-3 top-1/2 -translate-y-1/2 text-zinc-500 hover:text-zinc-200 transition-colors"
                  >
                    <EyeIcon visible={showPw} />
                  </button>
                </div>
                {mode === 'register' && <PasswordStrengthMeter password={password} />}
              </div>
            )}

            {mode === 'forgot' && (
              <div>
                <label htmlFor="newPassword" className="block text-xs font-semibold text-zinc-400 uppercase tracking-widest mb-1.5">
                  Desired New Password <span className="text-red-500">*</span>
                </label>
                <div className="relative">
                  <input
                    id="newPassword"
                    type={showNewPw ? 'text' : 'password'}
                    required
                    value={newPassword}
                    onChange={(e) => setNewPassword(e.target.value)}
                    placeholder="Min 8, max 16 chars"
                    className="w-full bg-[#18181b] border border-zinc-800 rounded-xl px-4 py-3 pr-11 text-sm text-white focus:outline-none focus:border-blue-500/60 focus:ring-1 focus:ring-blue-500/30 transition-all placeholder:text-zinc-600"
                  />
                  <button
                    type="button"
                    tabIndex={-1}
                    onClick={() => setShowNewPw((v) => !v)}
                    className="absolute right-3 top-1/2 -translate-y-1/2 text-zinc-500 hover:text-zinc-200 transition-colors"
                  >
                    <EyeIcon visible={showNewPw} />
                  </button>
                </div>
                <PasswordStrengthMeter password={newPassword} />
              </div>
            )}

            <button
              type="submit"
              disabled={loading}
              className="w-full py-3.5 px-4 bg-gradient-to-r from-blue-600 to-indigo-600 hover:from-blue-500 hover:to-indigo-500 active:scale-[0.98] transition-all rounded-xl font-semibold text-sm tracking-wide shadow-lg shadow-blue-500/20 disabled:opacity-50 disabled:pointer-events-none mt-2 cursor-pointer flex items-center justify-center gap-2"
            >
              {loading ? (
                <>
                  <svg className="animate-spin h-5 w-5 text-white" fill="none" viewBox="0 0 24 24">
                    <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
                    <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z" />
                  </svg>
                  <span>Processing...</span>
                </>
              ) : (
                <span>
                  {mode === 'register' && 'Request Registration'}
                  {mode === 'forgot' && 'Submit Reset Request'}
                  {mode === 'login' && 'Log In to Dashboard'}
                </span>
              )}
            </button>
          </form>

          <div className="mt-6 pt-6 border-t border-zinc-800/80 text-center flex flex-col gap-2">
            {mode !== 'login' ? (
              <button
                onClick={() => { setMode('login'); setError(null); setSuccessMsg(null); }}
                className="text-xs text-blue-400 hover:text-blue-300 font-medium transition-colors cursor-pointer"
              >
                Already have an approved account? Sign In
              </button>
            ) : (
              <button
                onClick={() => { setMode('register'); setError(null); setSuccessMsg(null); }}
                className="text-xs text-blue-400 hover:text-blue-300 font-medium transition-colors cursor-pointer"
              >
                Need monitoring access? Register account
              </button>
            )}
          </div>
        </div>
      </motion.div>
    </div>
  );
}
