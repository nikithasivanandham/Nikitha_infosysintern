import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Plane, UserRound, LockKeyhole, Eye, EyeOff, LogIn, UserPlus, PlaneTakeoff, RadioTower, BarChart3, ShieldCheck } from 'lucide-react';
import api from '../api';
import './Login.css';
import AirportScene from './AirportScene';
import './AirportScene.css';

export default function Login() {
  const [isSignup, setIsSignup] = useState(false);
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');
  const [loading, setLoading] = useState(false);
  const navigate = useNavigate();
  function switchMode() {
    setIsSignup(v => !v); setError(''); setSuccess('');
    setPassword(''); setConfirmPassword(''); setShowPassword(false);
  }
  async function submit(event) {
    event.preventDefault(); setError(''); setSuccess('');
    if (!username.trim() || !password.trim()) { setError('Please enter your username and password.'); return; }
    if (isSignup) {
      if (username.trim().length < 3) { setError('Username must contain at least 3 characters.'); return; }
      if (password.length < 8) { setError('Password must contain at least 8 characters.'); return; }
      if (password !== confirmPassword) { setError('Passwords do not match.'); return; }
    }
    setLoading(true);
    try {
      if (isSignup) {
        const response = await api.post('/auth/signup', {username: username.trim(), password, confirm_password: confirmPassword});
        if (response.status !== 201) throw new Error('Account registration was not completed.');
        setIsSignup(false); setPassword(''); setConfirmPassword(''); setShowPassword(false);
        setSuccess('Account created successfully! Please sign in with your credentials.');
      } else {
        const response = await api.post('/auth/login', {username: username.trim(), password});
        const token = response.data?.access_token;
        if (typeof token !== 'string' || !token.trim()) throw new Error('Login succeeded, but no valid access token was returned.');
        sessionStorage.setItem('airport-access-token', token);
        if (!sessionStorage.getItem('airport-access-token')) throw new Error('Unable to store the authentication token.');
        sessionStorage.removeItem('airport-demo-login');
        window.dispatchEvent(new Event('airport-login'));
        navigate('/', {replace: true});
      }
    } catch (err) {
      const detail = err.response?.data?.detail;
      setError(typeof detail === 'string' ? detail : isSignup ? 'Registration failed. Please try again.' : err.message || 'Login failed. Please check your credentials.');
    } finally { setLoading(false); }
  }
  return <main className="aoce-reference-page">
    <div className="aoce-reference-stage">
      <header className="aoce-top"><Plane/><strong>AOCE</strong><span>Airport Operations Coordination Engine</span><small>Airport Operations Portal</small></header>
      <AirportScene />
      <div className="aoce-welcome"><h2>Welcome to <strong>AOCE</strong></h2><h3>Smarter Coordination. Smoother Operations.</h3><p>An intelligent platform to coordinate airport operations,<br/> manage resources and keep flights on schedule.</p><div className="aoce-features">{[[PlaneTakeoff,'Live Flight Monitoring'],[RadioTower,'Smart Coordination'],[BarChart3,'Real-Time Insights'],[ShieldCheck,'Reliable Operations']].map(([Icon,label])=><div key={label}><Icon/><span>{label}</span></div>)}</div></div>
      <footer className="aoce-bottom"><Plane/> Efficient Airports. A Connected World.</footer>
      <section className={'aoce-reference-card' + (isSignup ? ' aoce-signup' : '')} aria-label="Airport Operations authentication">
        <div className="aoce-reference-logo"><Plane /></div>
        <h1>Airport Operations</h1><p className="aoce-subtitle">Coordination Engine</p>
        <h2>{isSignup ? 'Create Account' : 'Sign In'}</h2>
        <form onSubmit={submit}>
          <label htmlFor="username"><UserRound /> Username</label>
          <div className="aoce-reference-input"><UserRound /><input id="username" value={username} onChange={e=>{setUsername(e.target.value);setError('');}} placeholder="Enter your username" autoComplete="username" minLength={isSignup?3:1} maxLength={100} required /></div>
          <label htmlFor="password"><LockKeyhole /> Password</label>
          <div className="aoce-reference-input"><LockKeyhole /><input id="password" type={showPassword?'text':'password'} value={password} onChange={e=>{setPassword(e.target.value);setError('');}} placeholder="Enter your password" autoComplete={isSignup?'new-password':'current-password'} minLength={isSignup?8:1} maxLength={128} required /><button type="button" aria-label={showPassword?'Hide password':'Show password'} onClick={()=>setShowPassword(v=>!v)}>{showPassword?<Eye/>:<EyeOff/>}</button></div>
          {isSignup && <><label htmlFor="confirmPassword"><LockKeyhole /> Confirm Password</label><div className="aoce-reference-input"><LockKeyhole/><input id="confirmPassword" type={showPassword?'text':'password'} value={confirmPassword} onChange={e=>{setConfirmPassword(e.target.value);setError('');}} placeholder="Confirm your password" autoComplete="new-password" minLength={8} maxLength={128} required /></div></>}
          {error && <p className="aoce-reference-error" role="alert">{error}</p>}{success && <p className="aoce-reference-success" role="status">{success}</p>}
          <button className="aoce-reference-submit" disabled={loading} type="submit"><LogIn />{loading?(isSignup?'Creating Account...':'Signing In...'):(isSignup?'Create Account':'Sign In')}</button>
        </form>
        <div className="aoce-reference-switch"><p>{isSignup?'Already have an account?':"Don't have an account?"}</p><button type="button" disabled={loading} onClick={switchMode}><UserPlus />{isSignup?'Sign In':'Create an Account'}</button></div>
        <div className="aoce-reference-divider"><Plane /></div><p className="aoce-reference-footer">Airport Operations Coordination Engine</p>
      </section>
    </div>
  </main>;
}

