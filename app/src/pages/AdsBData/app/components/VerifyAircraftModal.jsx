import React, { useState, useEffect } from 'react';
import { ADSB_API_BASE, adsbAuthHeaders } from '../apiBase';

const WORLD_COUNTRIES = [
  { code: 'morocco', label: '🇲🇦 Morocco', name: 'Morocco' },
  { code: 'pakistan', label: '🇵🇰 Pakistan', name: 'Pakistan' },
  { code: 'china', label: '🇨🇳 China', name: 'China' },
  { code: 'india', label: '🇮🇳 India', name: 'India' },
  { code: 'turkey', label: '🇹🇷 Turkey', name: 'Turkey' },
  { code: 'united kingdom', label: '🇬🇧 United Kingdom', name: 'United Kingdom' },
  { code: 'united states', label: '🇺🇸 United States', name: 'United States' },
  { code: 'france', label: '🇫🇷 France', name: 'France' },
  { code: 'germany', label: '🇩🇪 Germany', name: 'Germany' },
  { code: 'italy', label: '🇮🇹 Italy', name: 'Italy' },
  { code: 'russia', label: '🇷🇺 Russia', name: 'Russia' },
  { code: 'saudi arabia', label: '🇸🇦 Saudi Arabia', name: 'Saudi Arabia' },
  { code: 'united arab emirates', label: '🇦🇪 United Arab Emirates', name: 'United Arab Emirates' },
  { code: 'iran', label: '🇮🇷 Iran', name: 'Iran' },
  { code: 'israel', label: '🇮🇱 Israel', name: 'Israel' },
  { code: 'nepal', label: '🇳🇵 Nepal', name: 'Nepal' },
  { code: 'bhutan', label: '🇧🇹 Bhutan', name: 'Bhutan' },
  { code: 'bangladesh', label: '🇧🇩 Bangladesh', name: 'Bangladesh' },
  { code: 'myanmar', label: '🇲🇲 Myanmar', name: 'Myanmar' },
  { code: 'sri lanka', label: '🇱🇰 Sri Lanka', name: 'Sri Lanka' },
  { code: 'japan', label: '🇯🇵 Japan', name: 'Japan' },
  { code: 'south korea', label: '🇰🇷 South Korea', name: 'South Korea' },
  { code: 'malaysia', label: '🇲🇾 Malaysia', name: 'Malaysia' },
  { code: 'singapore', label: '🇸🇬 Singapore', name: 'Singapore' },
  { code: 'thailand', label: '🇹🇭 Thailand', name: 'Thailand' },
  { code: 'indonesia', label: '🇮🇩 Indonesia', name: 'Indonesia' },
  { code: 'egypt', label: '🇪🇬 Egypt', name: 'Egypt' },
  { code: 'australia', label: '🇦🇺 Australia', name: 'Australia' },
  { code: 'canada', label: '🇨🇦 Canada', name: 'Canada' },
  { code: 'brazil', label: '🇧🇷 Brazil', name: 'Brazil' },
  { code: 'spain', label: '🇪🇸 Spain', name: 'Spain' },
  { code: 'netherlands', label: '🇳🇱 Netherlands', name: 'Netherlands' },
  { code: 'sweden', label: '🇸🇪 Sweden', name: 'Sweden' },
  { code: 'switzerland', label: '🇨🇭 Switzerland', name: 'Switzerland' }
];

export default function VerifyAircraftModal({ isOpen, onClose, flight, onVerified }) {
  const [hex, setHex] = useState('');
  const [registration, setRegistration] = useState('');
  const [regCountry, setRegCountry] = useState('');
  const [category, setCategory] = useState('');   // '' = keep the automatic classification
  const [subcategory, setSubcategory] = useState('Transport');
  const [model, setModel] = useState('');
  const [manufacturer, setManufacturer] = useState('');
  const [owner, setOwner] = useState('');
  const [notes, setNotes] = useState('');
  const [saving, setSaving] = useState(false);
  const [errorMsg, setErrorMsg] = useState(null);
  const [successMsg, setSuccessMsg] = useState(null);
  const [existingStatus, setExistingStatus] = useState(null);

  useEffect(() => {
    if (flight && isOpen) {
      const raw = flight.raw || {};
      const cleanHex = (flight.hex || raw.hex || '').trim().toUpperCase();
      const cleanReg = (flight.registration || raw.registration || '').trim().toUpperCase();
      let rawCountry = (flight.reg_country || raw.reg_country || '').trim();
      rawCountry = rawCountry.replace(/ \(predicted\)/i, '').trim();

      setHex(cleanHex);
      setRegistration(cleanReg);
      setRegCountry(rawCountry || '');
      setCategory('');   // never pre-select a category: confirming a country must not also assert Military
      setSubcategory(raw.aircraft_subcategory || '');
      setModel(flight.aircraft_model || raw.aircraft_model || '');
      setManufacturer(flight.manufacturer || raw.manufacturer || '');
      setOwner(flight.registered_owner || raw.registered_owner || '');
      setNotes(raw.verification_notes || `Verified by intelligence operator for ${flight.callsign || cleanHex}`);
      setErrorMsg(null);
      setSuccessMsg(null);
      setExistingStatus(null);

      if (cleanHex) {
        fetch(`${ADSB_API_BASE}/aircraft/registry/verification-status/${cleanHex}`, {
          headers: adsbAuthHeaders()
        })
          .then(r => r.json())
          .then(d => setExistingStatus(d))
          .catch(() => setExistingStatus(null));
      }
    }
  }, [flight?.hex, isOpen]);

  if (!isOpen || !flight) return null;

  const handleSave = async (e) => {
    e.preventDefault();
    if (!hex) {
      setErrorMsg('ICAO HEX ID is required.');
      return;
    }
    setSaving(true);
    setErrorMsg(null);

    try {
      const payload = {
        hex: hex.toUpperCase(),
        registration: registration.toUpperCase() || null,
        reg_country: regCountry || null,
        aircraft_category: category || null,
        aircraft_subcategory: subcategory || null,
        aircraft_model: model || null,
        manufacturer: manufacturer || null,
        registered_owner: owner || null,
        verification_notes: notes || null,
        source: 'overview_tab'
      };

      const res = await fetch(`${ADSB_API_BASE}/aircraft/registry/override`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...adsbAuthHeaders()
        },
        body: JSON.stringify(payload)
      });

      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || 'Failed to submit aircraft verification');
      }

      if (data.status === 'already_approved') {
        setSuccessMsg(data.message || '✅ Aircraft is already verified and approved in Master Registry. No duplicate update needed.');
      } else if (data.status === 'already_pending') {
        setErrorMsg(data.message || 'A verification request is already pending Admin review for this aircraft.');
        setSaving(false);
        return;
      } else if (data.status === 'pending_approval') {
        setSuccessMsg('⏳ Verification request submitted for Admin Approval! It has been queued in the Master Registry Overrides tab.');
      } else {
        setSuccessMsg('✓ Aircraft verified and updated in Master Registry! Military alerts for this aircraft start within about 2 minutes.');
      }
      if (onVerified) {
        onVerified(data.data);
      }
      setTimeout(() => {
        setSaving(false);
        onClose();
      }, 3000);
    } catch (err) {
      console.error('Save override error:', err);
      setErrorMsg(err.message || 'Error saving to database');
      setSaving(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/75 backdrop-blur-sm animate-fade-in">
      <div className="bg-[#0b101b] border border-blue-500/30 w-full max-w-lg rounded-xl shadow-2xl overflow-hidden flex flex-col max-h-[90vh]">
        {/* Header */}
        <div className="px-5 py-4 border-b border-blue-500/20 bg-[#0d1527] flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <span className="p-1.5 rounded-lg bg-blue-500/10 text-blue-400 border border-blue-500/30 text-base">
              🛡️
            </span>
            <div>
              <h3 className="text-sm font-bold text-white tracking-wide">
                Verify & Correct Aircraft Metadata
              </h3>
              <p className="text-[11px] text-[#8492D3]">
                Operator submissions are queued for Admin Approval before saving to Master Registry
              </p>
            </div>
          </div>
          <button
            onClick={onClose}
            className="p-1 text-slate-400 hover:text-white transition-colors rounded-lg hover:bg-slate-800/60"
          >
            ✕
          </button>
        </div>

        {/* Form Body */}
        <form onSubmit={handleSave} className="p-5 overflow-y-auto space-y-4 text-xs">
          {errorMsg && (
            <div className="p-2.5 rounded bg-red-500/10 border border-red-500/30 text-red-400 text-xs">
              {errorMsg}
            </div>
          )}
          {successMsg && (
            <div className="p-2.5 rounded bg-emerald-500/10 border border-emerald-500/30 text-emerald-400 text-xs font-semibold">
              ✓ {successMsg}
            </div>
          )}

          {existingStatus?.is_verified && (
            <div className="p-2.5 rounded bg-emerald-500/10 border border-emerald-500/30 text-emerald-300 text-xs flex items-center gap-2">
              <span className="text-base">🛡️</span>
              <div>
                <span className="font-bold">Already Approved in Master Registry</span>
                {existingStatus.verified_record?.verified_by && (
                  <span className="text-emerald-400/90 ml-1 font-semibold">
                    (Verified by {existingStatus.verified_record.verified_by})
                  </span>
                )}
                <div className="text-[10px] text-emerald-400/70 mt-0.5">
                  This aircraft is already official. Submitting will send an update request for Administrator approval.
                </div>
              </div>
            </div>
          )}

          {existingStatus?.has_pending && (
            <div className="p-2.5 rounded bg-amber-500/10 border border-amber-500/30 text-amber-300 text-xs flex items-center gap-2">
              <span className="text-base">⏳</span>
              <div>
                <span className="font-bold">Pending Admin Approval</span>
                {existingStatus.pending_request?.submitted_by_username && (
                  <span className="text-amber-400/90 ml-1 font-semibold">
                    (Submitted by {existingStatus.pending_request.submitted_by_username})
                  </span>
                )}
                <div className="text-[10px] text-amber-400/70 mt-0.5">
                  A verification request for this aircraft is currently awaiting Administrator review.
                </div>
              </div>
            </div>
          )}

          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block text-[10px] font-semibold text-slate-400 uppercase tracking-wider mb-1">
                ICAO HEX ID (Fixed)
              </label>
              <input
                type="text"
                disabled
                value={hex}
                className="w-full px-3 py-2 rounded bg-black/40 border border-slate-700/50 text-slate-300 font-mono text-xs cursor-not-allowed"
              />
            </div>
            <div>
              <label className="block text-[10px] font-semibold text-slate-400 uppercase tracking-wider mb-1">
                Registration / Tail No.
              </label>
              <input
                type="text"
                value={registration}
                onChange={(e) => setRegistration(e.target.value.toUpperCase())}
                placeholder="e.g. CN-AOF, VT-IAF"
                className="w-full px-3 py-2 rounded bg-[#060a14] border border-blue-500/30 text-white font-mono text-xs focus:outline-none focus:border-blue-400"
              />
            </div>
          </div>

          <div>
            <label className="block text-[10px] font-semibold text-slate-400 uppercase tracking-wider mb-1">
              Registration Country 🚩
            </label>
            <input
              list="country-options"
              type="text"
              value={regCountry}
              onChange={(e) => setRegCountry(e.target.value)}
              placeholder="Type or select Country (e.g. Morocco, Pakistan, India)"
              className="w-full px-3 py-2 rounded bg-[#060a14] border border-blue-500/30 text-white text-xs focus:outline-none focus:border-blue-400 font-medium"
            />
            <datalist id="country-options">
              <option value="Unknown">Unknown (not sure / wrongly predicted)</option>
              {WORLD_COUNTRIES.map((c) => (
                <option key={c.code} value={c.name}>{c.label}</option>
              ))}
            </datalist>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block text-[10px] font-semibold text-slate-400 uppercase tracking-wider mb-1">
                Aircraft Category
              </label>
              <select
                value={category}
                onChange={(e) => setCategory(e.target.value)}
                className="w-full px-3 py-2 rounded bg-[#060a14] border border-blue-500/30 text-white text-xs focus:outline-none focus:border-blue-400"
              >
                <option value="">— keep automatic classification —</option>
                <option value="Military">Military 🛡️</option>
                <option value="VIP">VIP / Head of State 👑</option>
                <option value="Commercial">Commercial ✈️</option>
                <option value="UAV">UAV / Drone 🛸</option>
                <option value="Private">Private / Business Jet 🛩️</option>
                <option value="General Aviation">General Aviation</option>
                <option value="Cargo">Cargo / Logistics 📦</option>
                <option value="Other">Other / Special Mission</option>
              </select>
            </div>
            <div>
              <label className="block text-[10px] font-semibold text-slate-400 uppercase tracking-wider mb-1">
                Sub-Category
              </label>
              <select
                value={subcategory}
                onChange={(e) => setSubcategory(e.target.value)}
                className="w-full px-3 py-2 rounded bg-[#060a14] border border-blue-500/30 text-white text-xs focus:outline-none focus:border-blue-400"
              >
                <option value="Fighter">Fighter / Interceptor</option>
                <option value="Transport">Tactical Transport / Cargo</option>
                <option value="Bomber">Strategic Bomber</option>
                <option value="Reconnaissance">Reconnaissance / ISR</option>
                <option value="Tanker">Aerial Refueller</option>
                <option value="Helicopter">Military Helicopter</option>
                <option value="Trainer">Military Trainer</option>
                <option value="VIP Transport">VIP State Aircraft</option>
                <option value="Passenger">Passenger Commercial</option>
                <option value="Business Jet">Business Jet</option>
                <option value="UAV">Unmanned Drone</option>
                <option value="Other">Special Operations</option>
              </select>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block text-[10px] font-semibold text-slate-400 uppercase tracking-wider mb-1">
                Aircraft Model
              </label>
              <input
                type="text"
                value={model}
                onChange={(e) => setModel(e.target.value)}
                placeholder="e.g. C-130H, F-16C, Il-76"
                className="w-full px-3 py-2 rounded bg-[#060a14] border border-blue-500/30 text-white text-xs focus:outline-none focus:border-blue-400"
              />
            </div>
            <div>
              <label className="block text-[10px] font-semibold text-slate-400 uppercase tracking-wider mb-1">
                Manufacturer
              </label>
              <input
                type="text"
                value={manufacturer}
                onChange={(e) => setManufacturer(e.target.value)}
                placeholder="e.g. Lockheed Martin, Boeing"
                className="w-full px-3 py-2 rounded bg-[#060a14] border border-blue-500/30 text-white text-xs focus:outline-none focus:border-blue-400"
              />
            </div>
          </div>

          <div>
            <label className="block text-[10px] font-semibold text-slate-400 uppercase tracking-wider mb-1">
              Registered Owner / Air Force / Operator
            </label>
            <input
              type="text"
              value={owner}
              onChange={(e) => setOwner(e.target.value)}
              placeholder="e.g. Royal Moroccan Air Force, Pakistan Air Force"
              className="w-full px-3 py-2 rounded bg-[#060a14] border border-blue-500/30 text-white text-xs focus:outline-none focus:border-blue-400"
            />
          </div>

          <div>
            <label className="block text-[10px] font-semibold text-slate-400 uppercase tracking-wider mb-1">
              Verification Notes & Intelligence Remarks
            </label>
            <textarea
              rows="2"
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              placeholder="Reason for verification, evidence, callsign pattern..."
              className="w-full px-3 py-2 rounded bg-[#060a14] border border-blue-500/30 text-white text-xs focus:outline-none focus:border-blue-400 resize-none"
            />
          </div>

          {/* Footer Actions */}
          <div className="pt-3 border-t border-slate-800 flex items-center justify-end gap-3">
            <button
              type="button"
              onClick={onClose}
              className="px-4 py-2 rounded bg-slate-800 hover:bg-slate-700 text-slate-300 transition-colors text-xs font-medium"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={saving}
              className="px-5 py-2 rounded bg-gradient-to-r from-blue-600 to-indigo-600 hover:from-blue-500 hover:to-indigo-500 text-white font-semibold transition-all text-xs flex items-center gap-2 shadow-lg shadow-blue-500/20 disabled:opacity-50"
            >
              {saving ? 'Submitting...' : '⏳ Submit for Admin Approval'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
