import React, { useState } from 'react';
import { signInWithEmailAndPassword, signOut, User } from 'firebase/auth';
import { auth } from '../../firebase';
import { apiFetch } from '../../api/client';

interface LoginModalProps {
  isOpen: boolean;
  onClose: () => void;
  currentUser: User | null;
  currentRole: string | null;
  onLoginSuccess: (user: User, role: string) => void;
}

const ALLOWED_OPS_ROLES = ['viewer', 'evaluator', 'operator', 'admin'];

export default function LoginModal({
  isOpen,
  onClose,
  currentUser,
  currentRole,
  onLoginSuccess,
}: LoginModalProps) {
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  if (!isOpen) return null;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setLoading(true);

    try {
      const cred = await signInWithEmailAndPassword(auth, email.trim(), password);
      try {
        const profile = await apiFetch<{ role: string }>('/auth/me');
        const role = (profile?.role || 'customer').toLowerCase();

        if (!ALLOWED_OPS_ROLES.includes(role)) {
          setError(
            `Access Denied: Account '${cred.user.email}' has role '${role}'. Only viewer, evaluator, operator, or admin roles may access the operations console.`
          );
          setLoading(false);
          return;
        }

        onLoginSuccess(cred.user, role);
        onClose();
      } catch (profileErr: any) {
        setError(profileErr.message || 'Failed to verify account permissions.');
      }
    } catch (err: any) {
      const code = err.code || '';
      if (code.includes('user-not-found') || code.includes('wrong-password') || code.includes('invalid-credential')) {
        setError('Invalid credentials.');
      } else {
        setError(err.message || 'Sign in failed.');
      }
    } finally {
      setLoading(false);
    }
  };

  const handleSignOut = async () => {
    setLoading(true);
    try {
      await signOut(auth);
      setError(null);
      onClose();
    } catch (err: any) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  const isUnauthorizedRole = Boolean(currentUser && currentRole && !ALLOWED_OPS_ROLES.includes(currentRole));

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 backdrop-blur-md p-4">
      <div className="bg-[#0b0b0f] border border-white/10 rounded-3xl max-w-md w-full p-8 shadow-2xl relative text-zinc-100">
        {!isUnauthorizedRole && (
          <button
            onClick={onClose}
            aria-label="Close login modal"
            className="absolute top-5 right-5 w-8 h-8 rounded-full border border-white/10 text-zinc-400 hover:text-white hover:border-orange-500/40 flex items-center justify-center text-sm transition"
          >
            ✕
          </button>
        )}

        {currentUser && !isUnauthorizedRole ? (
          <div className="space-y-5">
            <div>
              <span className="text-[11px] font-mono uppercase tracking-[0.2em] text-orange-400">Operations Session</span>
              <h2 className="text-2xl font-bold mt-1 text-white">Authenticated</h2>
            </div>
            <div className="bg-[#050507] border border-white/10 rounded-2xl p-4 space-y-2 text-xs">
              <div className="flex justify-between items-center">
                <span className="text-zinc-400">Account</span>
                <span className="font-mono text-white">{currentUser.email}</span>
              </div>
              <div className="flex justify-between items-center">
                <span className="text-zinc-400">Role</span>
                <span className="font-mono uppercase font-bold text-orange-300 bg-orange-500/10 px-2 py-0.5 rounded border border-orange-500/30">
                  {currentRole || 'UNKNOWN'}
                </span>
              </div>
              <div className="text-zinc-500 font-mono text-[11px] pt-1 truncate">UID: {currentUser.uid}</div>
            </div>
            <button
              onClick={handleSignOut}
              disabled={loading}
              className="w-full bg-white/10 hover:bg-red-500/20 border border-white/15 hover:border-red-500/40 text-white font-medium py-3 px-4 rounded-xl transition"
            >
              {loading ? 'Signing out...' : 'Sign Out'}
            </button>
          </div>
        ) : (
          <div>
            <div className="flex items-center gap-2.5 mb-2">
              <span className="w-2.5 h-2.5 rounded-full bg-orange-500 shadow-[0_0_10px_rgba(249,115,22,0.8)]" />
              <span className="text-[11px] font-mono uppercase tracking-[0.2em] text-orange-400">Access Control</span>
            </div>
            <h2 className="text-2xl font-bold text-white mb-1.5">Operations Console Sign In</h2>
            <p className="text-xs text-zinc-400 mb-6 leading-relaxed">
              Restricted to authorized personnel (Admin, Operator, Evaluator, or Viewer).
            </p>

            {error && (
              <div className="mb-5 p-3.5 bg-red-950/50 border border-red-500/40 text-red-200 text-xs rounded-xl leading-relaxed">
                {error}
              </div>
            )}

            {isUnauthorizedRole ? (
              <div className="space-y-4">
                <button
                  onClick={handleSignOut}
                  disabled={loading}
                  className="w-full bg-white/10 hover:bg-white/15 border border-white/15 text-white font-medium py-3 px-4 rounded-xl transition"
                >
                  Sign Out &amp; Switch Account
                </button>
              </div>
            ) : (
              <form onSubmit={handleSubmit} className="space-y-4">
                <div>
                  <label className="block text-[11px] font-mono uppercase tracking-wider text-zinc-400 mb-1.5">
                    Operator Email
                  </label>
                  <input
                    type="email"
                    required
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    placeholder="admin@autopack.test"
                    className="w-full bg-[#050507] border border-white/15 rounded-xl px-4 py-2.5 text-sm text-white placeholder-zinc-600 focus:outline-none focus:border-orange-500"
                  />
                </div>

                <div>
                  <label className="block text-[11px] font-mono uppercase tracking-wider text-zinc-400 mb-1.5">
                    Password
                  </label>
                  <input
                    type="password"
                    required
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    placeholder="••••••••"
                    className="w-full bg-[#050507] border border-white/15 rounded-xl px-4 py-2.5 text-sm text-white placeholder-zinc-600 focus:outline-none focus:border-orange-500"
                  />
                </div>

                <button
                  type="submit"
                  disabled={loading}
                  className="w-full bg-orange-500 hover:bg-orange-400 text-black font-semibold py-3 px-4 rounded-xl transition disabled:opacity-50 shadow-lg shadow-orange-500/20"
                >
                  {loading ? 'Authenticating...' : 'Sign In to Operations'}
                </button>
              </form>
            )}

            <div className="mt-5 pt-4 border-t border-white/10 text-center text-[11px] font-mono text-zinc-500">
              Public self-registration is disabled for Operations Console.
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
