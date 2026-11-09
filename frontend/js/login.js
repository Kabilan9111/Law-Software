/**
 * LexFlow — Premium Cinematic Login Page Interactions & Motion Engine
 * Features:
 * - Golden ambient stardust particle physics (Canvas-based)
 * - Lady Justice mouse parallax depth tracking
 * - Smooth Admin/Bank role selection with state reflection
 * - Password visibility toggle
 * - Polished Sign In interaction state & preview feedback
 * - Reduced-motion accessibility enforcement
 */

(function () {
  'use strict';

  // State Management
  const state = {
    selectedRole: 'admin', // 'admin' | 'bank'
    isPasswordVisible: false,
    isLoading: false,
    reducedMotion: window.matchMedia('(prefers-reduced-motion: reduce)').matches
  };

  // DOM Elements
  const DOM = {
    canvas: document.getElementById('particleCanvas'),
    justiceWrapper: document.getElementById('justiceArtWrapper'),
    justiceImage: document.getElementById('justiceImage'),
    roleAdminCard: document.getElementById('roleCardAdmin'),
    roleBankCard: document.getElementById('roleCardBank'),
    usernameInput: document.getElementById('usernameInput'),
    passwordInput: document.getElementById('passwordInput'),
    passwordToggleBtn: document.getElementById('passwordToggleBtn'),
    eyeIconOpen: document.getElementById('eyeIconOpen'),
    eyeIconClosed: document.getElementById('eyeIconClosed'),
    loginForm: document.getElementById('loginForm'),
    submitBtn: document.getElementById('submitBtn'),
    btnLabelText: document.getElementById('btnLabelText'),
    forgotPasswordLink: document.getElementById('forgotPasswordLink'),
    toast: document.getElementById('loginToast'),
    toastTitle: document.getElementById('toastTitle'),
    toastMsg: document.getElementById('toastMsg')
  };

  /* ==========================================================================
     1. Golden Stardust Canvas Particle System
     ========================================================================== */

  class StardustSystem {
    constructor(canvas) {
      if (!canvas || state.reducedMotion) return;
      this.canvas = canvas;
      this.ctx = canvas.getContext('2d');
      this.particles = [];
      this.numParticles = 45;
      this.animationFrameId = null;

      this.resize();
      this.initParticles();
      this.bindEvents();
      this.animate();
    }

    resize() {
      this.width = this.canvas.width = window.innerWidth;
      this.height = this.canvas.height = window.innerHeight;
    }

    initParticles() {
      this.particles = [];
      for (let i = 0; i < this.numParticles; i++) {
        this.particles.push({
          x: Math.random() * this.width,
          y: Math.random() * this.height,
          radius: Math.random() * 1.8 + 0.6,
          color: Math.random() > 0.4 ? 'rgba(212, 175, 55, ' : 'rgba(244, 228, 186, ',
          opacity: Math.random() * 0.6 + 0.2,
          speedY: Math.random() * 0.4 + 0.15,
          speedX: (Math.random() - 0.5) * 0.25,
          oscillation: Math.random() * Math.PI * 2,
          oscillationSpeed: Math.random() * 0.02 + 0.01
        });
      }
    }

    bindEvents() {
      window.addEventListener('resize', () => {
        this.resize();
        this.initParticles();
      });
    }

    animate() {
      this.ctx.clearRect(0, 0, this.width, this.height);

      for (let i = 0; i < this.particles.length; i++) {
        const p = this.particles[i];
        p.y -= p.speedY;
        p.oscillation += p.oscillationSpeed;
        p.x += Math.sin(p.oscillation) * 0.35 + p.speedX;

        // Wrap around viewport
        if (p.y < -10) {
          p.y = this.height + 10;
          p.x = Math.random() * this.width;
        }
        if (p.x < -10) p.x = this.width + 10;
        if (p.x > this.width + 10) p.x = -10;

        // Draw particle with gentle glow
        this.ctx.beginPath();
        this.ctx.arc(p.x, p.y, p.radius, 0, Math.PI * 2);
        this.ctx.fillStyle = p.color + p.opacity + ')';
        this.ctx.shadowBlur = p.radius * 4;
        this.ctx.shadowColor = 'rgba(212, 175, 55, 0.5)';
        this.ctx.fill();
        this.ctx.shadowBlur = 0;
      }

      this.animationFrameId = requestAnimationFrame(() => this.animate());
    }

    destroy() {
      if (this.animationFrameId) {
        cancelAnimationFrame(this.animationFrameId);
      }
    }
  }

  /* ==========================================================================
     2. Lady Justice Parallax Depth Effect
     ========================================================================== */

  function setupParallax() {
    if (state.reducedMotion || !DOM.justiceWrapper || !DOM.justiceImage) return;

    let targetX = 0;
    let targetY = 0;
    let currentX = 0;
    let currentY = 0;

    window.addEventListener('mousemove', (e) => {
      const { innerWidth, innerHeight } = window;
      // Calculate normalized coords (-1 to 1)
      const normX = (e.clientX / innerWidth) - 0.5;
      const normY = (e.clientY / innerHeight) - 0.5;

      targetX = normX * 14;
      targetY = normY * 10;
    });

    function updateParallax() {
      // Linear interpolation (lerp) for silky smooth movement
      currentX += (targetX - currentX) * 0.05;
      currentY += (targetY - currentY) * 0.05;

      DOM.justiceImage.style.transform = `scale(1.04) translate3d(${currentX}px, ${currentY}px, 0)`;
      requestAnimationFrame(updateParallax);
    }

    requestAnimationFrame(updateParallax);
  }

  /* ==========================================================================
     3. Role Card Selection (Admin vs Bank)
     ========================================================================== */

  function setupRoleSelection() {
    if (!DOM.roleAdminCard || !DOM.roleBankCard) return;

    function selectRole(role) {
      state.selectedRole = role;

      if (role === 'admin') {
        DOM.roleAdminCard.classList.add('active');
        DOM.roleAdminCard.setAttribute('aria-checked', 'true');
        DOM.roleBankCard.classList.remove('active');
        DOM.roleBankCard.setAttribute('aria-checked', 'false');

        if (DOM.usernameInput) {
          DOM.usernameInput.placeholder = 'counsel@lexflow.legal';
        }
      } else {
        DOM.roleBankCard.classList.add('active');
        DOM.roleBankCard.setAttribute('aria-checked', 'true');
        DOM.roleAdminCard.classList.remove('active');
        DOM.roleAdminCard.setAttribute('aria-checked', 'false');

        if (DOM.usernameInput) {
          DOM.usernameInput.placeholder = 'officer@hdfcbank.com';
        }
      }
    }

    DOM.roleAdminCard.addEventListener('click', () => selectRole('admin'));
    DOM.roleBankCard.addEventListener('click', () => selectRole('bank'));

    // Keyboard accessibility (Space / Enter)
    [DOM.roleAdminCard, DOM.roleBankCard].forEach((card) => {
      card.addEventListener('keydown', (e) => {
        if (e.key === ' ' || e.key === 'Enter') {
          e.preventDefault();
          const targetRole = card.getAttribute('data-role');
          selectRole(targetRole);
        }
      });
    });
  }

  /* ==========================================================================
     4. Password Visibility Toggle
     ========================================================================== */

  function setupPasswordToggle() {
    if (!DOM.passwordToggleBtn || !DOM.passwordInput) return;

    DOM.passwordToggleBtn.addEventListener('click', (e) => {
      e.preventDefault();
      state.isPasswordVisible = !state.isPasswordVisible;

      if (state.isPasswordVisible) {
        DOM.passwordInput.type = 'text';
        DOM.eyeIconOpen.style.display = 'none';
        DOM.eyeIconClosed.style.display = 'block';
        DOM.passwordToggleBtn.setAttribute('aria-label', 'Hide password');
      } else {
        DOM.passwordInput.type = 'password';
        DOM.eyeIconOpen.style.display = 'block';
        DOM.eyeIconClosed.style.display = 'none';
        DOM.passwordToggleBtn.setAttribute('aria-label', 'Show password');
      }
    });
  }

  /* ==========================================================================
     5. Input Focus Animations
     ========================================================================== */

  function setupInputAnimations() {
    const wrappers = document.querySelectorAll('.input-field-wrapper');
    wrappers.forEach((wrapper) => {
      const input = wrapper.querySelector('.auth-input');
      if (!input) return;

      input.addEventListener('focus', () => {
        wrapper.classList.add('focused');
      });

      input.addEventListener('blur', () => {
        wrapper.classList.remove('focused');
      });
    });
  }

  /* ==========================================================================
     6. Toast Notification Helper
     ========================================================================== */

  let toastTimeout = null;
  function showToast(title, message) {
    if (!DOM.toast) return;

    if (DOM.toastTitle) DOM.toastTitle.textContent = title;
    if (DOM.toastMsg) DOM.toastMsg.textContent = message;

    DOM.toast.classList.add('show');

    if (toastTimeout) clearTimeout(toastTimeout);
    toastTimeout = setTimeout(() => {
      DOM.toast.classList.remove('show');
    }, 4500);
  }

  /* ==========================================================================
     7. Sign In Button Interaction State
     ========================================================================== */

  function setupFormSubmission() {
    if (!DOM.loginForm) return;

    DOM.loginForm.addEventListener('submit', async (e) => {
      e.preventDefault();

      if (state.isLoading) return;

      const username = DOM.usernameInput ? DOM.usernameInput.value.trim() : '';
      const password = DOM.passwordInput ? DOM.passwordInput.value : '';

      // Validate non-empty inputs
      if (!username || !password) {
        showToast(
          'Input Required',
          'Please enter your username and password.'
        );
        return;
      }

      // Enter Interaction State
      state.isLoading = true;
      DOM.submitBtn.classList.add('loading');
      DOM.btnLabelText.textContent = 'Verifying Credentials...';

      try {
        const response = await fetch('/api/auth/login', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json'
          },
          body: JSON.stringify({
            username: username,
            password: password,
            role: state.selectedRole
          })
        });

        const data = await response.json();

        if (response.ok && data.success) {
          // Store authentication session metadata in sessionStorage
          sessionStorage.setItem('lexflow_token', data.access_token);
          sessionStorage.setItem('lexflow_role', data.user.role);
          sessionStorage.setItem('lexflow_user', JSON.stringify(data.user));

          DOM.btnLabelText.textContent = 'Access Granted...';
          showToast(
            'Authentication Successful',
            `Welcome ${data.user.full_name || data.user.username}. Redirecting...`
          );

          // Smooth redirect to dashboard
          setTimeout(() => {
            window.location.href = data.redirect_url || '/dashboard';
          }, 600);
        } else {
          // Authentication failure or role mismatch
          state.isLoading = false;
          DOM.submitBtn.classList.remove('loading');
          DOM.btnLabelText.textContent = 'Sign In to Portal';

          const errorDetail = data.detail || 'Authentication failed. Please verify credentials.';
          showToast('Authentication Rejected', errorDetail);
        }
      } catch (err) {
        state.isLoading = false;
        DOM.submitBtn.classList.remove('loading');
        DOM.btnLabelText.textContent = 'Sign In to Portal';
        showToast('Connection Error', 'Could not reach LexFlow authentication gateway.');
      }
    });

    if (DOM.forgotPasswordLink) {
      DOM.forgotPasswordLink.addEventListener('click', (e) => {
        e.preventDefault();
        showToast(
          'Security Recovery Protocol',
          'LexFlow utilizes zero-knowledge credential recovery. Contact your firm Master Security Officer for key reissuance.'
        );
      });
    }
  }

  /* ==========================================================================
     Initialize on DOM Ready
     ========================================================================== */

  document.addEventListener('DOMContentLoaded', () => {
    new StardustSystem(DOM.canvas);
    setupParallax();
    setupRoleSelection();
    setupPasswordToggle();
    setupInputAnimations();
    setupFormSubmission();
  });

})();

