import React, { useState } from 'react';
import {
  signInWithEmailAndPassword,
  createUserWithEmailAndPassword,
  signOut,
  User
} from 'firebase/auth';
import { auth } from '../firebase';
import { apiFetch } from '../api/client';

interface AuthModalProps {
  isOpen: boolean;
  onClose: () => void;
  currentUser: User | null;
  onAuthSuccess: (user: User) => void;
}

export default function AuthModal({ isOpen, onClose, currentUser, onAuthSuccess }: AuthModalProps) {
  const [isRegister, setIsRegister] = useState(false);
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  if (!isOpen) return null;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setLoading(true);

    try {
      if (isRegister) {
        const cred = await createUserWithEmailAndPassword(auth, email.trim(), password);
        await apiFetch('/orders/customers/register', {
          method: 'POST',
          body: JSON.stringify({
            customer_id: cred.user.uid,
            email: cred.user.email,
            display_name: displayName.trim() || email.split('@')[0],
          }),
        });
        onAuthSuccess(cred.user);
        onClose();
      } else {
        const cred = await signInWithEmailAndPassword(auth, email.trim(), password);
        onAuthSuccess(cred.user);
        onClose();
      }
    } catch (err: any) {
      const code = err.code || '';
      if (code.includes('user-not-found') || code.includes('wrong-password') || code.includes('invalid-credential')) {
        setError('Invalid email or password.');
      } else if (code.includes('email-already-in-use')) {
        setError('An account with this email already exists.');
      } else if (code.includes('weak-password')) {
        setError('Password should be at least 6 characters.');
      } else {
        setError(err.message || 'Authentication failed.');
      }
    } finally {
      setLoading(false);
    }
  };

  const handleSignOut = async () => {
    setLoading(true);
    try {
      await signOut(auth);
      onClose();
    } catch (err: any) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 backdrop-blur-md p-4">
      <div className="bg-[#0c0c10] border border-white/10 rounded-3xl max-w-md w-full p-8 shadow-2xl relative text-zinc-100">
        <button
          onClick={onClose}
          aria-label="Close modal"
          className="absolute top-5 right-5 w-8 h-8 rounded-full border border-white/10 text-zinc-400 hover:text-white hover:border-orange-500/40 flex items-center justify-center text-sm transition"
        >
          ✕
        </button>

        {currentUser ? (
          <div className="space-y-5">
            <div>
              <span className="text-[11px] font-mono uppercase tracking-[0.2em] text-orange-400">Account Session</span>
              <h2 className="text-2xl font-bold mt-1 text-white">Signed In</h2>
            </div>
            <div className="bg-[#050507] border border-white/10 rounded-2xl p-4 space-y-1.5 text-sm">
              <div className="text-zinc-400 text-xs">Email</div>
              <div className="font-mono text-white">{currentUser.email}</div>
              <div className="text-zinc-500 text-[11px] font-mono pt-1 truncate">ID: {currentUser.uid}</div>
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
            <span className="text-[11px] font-mono uppercase tracking-[0.2em] text-orange-400">
              {isRegister ? 'Create Account' : 'Welcome Back'}
            </span>
            <h2 className="text-2xl font-bold mt-1 mb-2 text-white">
              {isRegister ? 'Register with AutoPack' : 'Customer Sign In'}
            </h2>
            <p className="text-xs text-zinc-400 mb-6 leading-relaxed">
              {isRegister
                ? 'Create a customer account to manage orders, track production milestones, and maintain a prototype billing balance.'
                : 'Sign in to view your active production orders, notifications, and invoice history.'}
            </p>

            {error && (
              <div className="mb-5 p-3.5 bg-red-950/50 border border-red-500/40 text-red-200 text-xs rounded-xl">
                {error}
              </div>
            )}

            <form onSubmit={handleSubmit} className="space-y-4">
              {isRegister && (
                <div>
                  <label className="block text-[11px] font-mono uppercase tracking-wider text-zinc-400 mb-1.5">
                    Full Name
                  </label>
                  <input
                    type="text"
                    value={displayName}
                    onChange={(e) => setDisplayName(e.target.value)}
                    placeholder="Jane Doe"
                    className="w-full bg-[#050507] border border-white/15 rounded-xl px-4 py-2.5 text-sm text-white placeholder-zinc-600 focus:outline-none focus:border-orange-500"
                  />
                </div>
              )}

              <div>
                <label className="block text-[11px] font-mono uppercase tracking-wider text-zinc-400 mb-1.5">
                  Email Address
                </label>
                <input
                  type="email"
                  required
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="customer@example.com"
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
                {loading ? 'Please wait...' : isRegister ? 'Create Account' : 'Sign In'}
              </button>
            </form>

            <div className="mt-6 pt-5 border-t border-white/10 text-center text-xs text-zinc-400">
              {isRegister ? (
                <span>
                  Already have an account?{' '}
                  <button
                    onClick={() => { setIsRegister(false); setError(null); }}
                    className="text-orange-400 hover:text-orange-300 font-semibold"
                  >
                    Sign In
                  </button>
                </span>
              ) : (
                <span>
                  New to AutoPack?{' '}
                  <button
                    onClick={() => { setIsRegister(true); setError(null); }}
                    className="text-orange-400 hover:text-orange-300 font-semibold"
                  >
                    Create an account
                  </button>
                </span>
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
