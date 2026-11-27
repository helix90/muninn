"""
Authentication views for Muninn application
"""

import logging
from flask import render_template, redirect, url_for, flash, request, jsonify
from flask_login import login_user, logout_user, current_user, login_required
from app.auth import auth
from app.auth.forms import (
    LoginForm, RegistrationForm, ChangePasswordForm,
    ForgotUsernameForm, ForgotPasswordForm, ResetPasswordForm, TimezoneForm
)
from app.extensions import db
from app.models import User

logger = logging.getLogger(__name__)


@auth.route('/login', methods=['GET', 'POST'])
def login():
    """User login route."""
    if current_user.is_authenticated:
        return redirect(url_for('main.index'))

    form = LoginForm()
    if form.validate_on_submit():
        # Find user by username
        user = db.session.query(User).filter_by(username=form.username.data).first()

        if user and user.check_password(form.password.data):
            # Check if account is active
            if not user.is_active:
                flash('Your account is inactive. Please contact an administrator.', 'error')
                return render_template('auth/login.html', form=form)

            # Log the user in
            login_user(user, remember=form.remember_me.data)
            logger.info(f'User {user.username} logged in successfully')

            # Redirect to next page or index
            next_page = request.args.get('next')
            if next_page and next_page.startswith('/'):
                return redirect(next_page)
            return redirect(url_for('main.index'))

        flash('Invalid username or password', 'error')

    return render_template('auth/login.html', form=form)


@auth.route('/register', methods=['GET', 'POST'])
def register():
    """User registration route."""
    if current_user.is_authenticated:
        return redirect(url_for('main.index'))

    form = RegistrationForm()
    if form.validate_on_submit():
        try:
            # Create new user
            user = User(
                username=form.username.data,
                email=form.email.data,
                password=form.password.data
            )
            db.session.add(user)
            db.session.commit()

            logger.info(f'New user registered: {user.username}')
            flash(f'Registration successful! Welcome, {user.username}. Please log in.', 'success')
            return redirect(url_for('auth.login'))

        except Exception as e:
            db.session.rollback()
            logger.error(f'Error during registration: {e}')
            flash('An error occurred during registration. Please try again.', 'error')

    return render_template('auth/register.html', form=form)


@auth.route('/forgot-username', methods=['GET', 'POST'])
def forgot_username():
    """Look up a username by email address."""
    if current_user.is_authenticated:
        return redirect(url_for('main.index'))

    form = ForgotUsernameForm()
    found_username = None
    if form.validate_on_submit():
        user = db.session.query(User).filter_by(email=form.email.data.lower()).first()
        if user:
            found_username = user.username
        else:
            # Always show the same UI — don't reveal whether email exists
            found_username = None
            flash('If that email is registered, the username will appear below.', 'info')

    return render_template('auth/forgot_username.html', form=form, found_username=found_username)


@auth.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password():
    """Generate a password reset link for the given email."""
    if current_user.is_authenticated:
        return redirect(url_for('main.index'))

    form = ForgotPasswordForm()
    reset_url = None
    if form.validate_on_submit():
        user = db.session.query(User).filter_by(email=form.email.data.lower()).first()
        if user:
            token = user.generate_reset_token()
            db.session.commit()
            reset_url = url_for('auth.reset_password', token=token, _external=True)
            logger.info(f'Password reset token generated for user {user.username}')
        else:
            flash('If that email is registered, a reset link will appear below.', 'info')

    return render_template('auth/forgot_password.html', form=form, reset_url=reset_url)


@auth.route('/reset-password/<token>', methods=['GET', 'POST'])
def reset_password(token):
    """Reset password using a valid token."""
    if current_user.is_authenticated:
        return redirect(url_for('main.index'))

    user = User.verify_reset_token(token)
    if user is None:
        flash('This password reset link is invalid or has expired.', 'error')
        return redirect(url_for('auth.forgot_password'))

    form = ResetPasswordForm()
    if form.validate_on_submit():
        try:
            user.set_password(form.new_password.data)
            user.clear_reset_token()
            db.session.commit()
            logger.info(f'User {user.username} reset their password')
            flash('Your password has been reset. You can now log in.', 'success')
            return redirect(url_for('auth.login'))
        except Exception as e:
            db.session.rollback()
            logger.error(f'Error resetting password: {e}')
            flash('An error occurred. Please try again.', 'error')

    return render_template('auth/reset_password.html', form=form, token=token)


@auth.route('/logout')
@login_required
def logout():
    """User logout route."""
    username = current_user.username
    logout_user()
    logger.info(f'User {username} logged out')
    flash('You have been logged out successfully.', 'info')
    return redirect(url_for('auth.login'))


def _timezone_form(**kwargs):
    from flask import current_app
    return TimezoneForm(
        system_default=current_app.config.get('TIMEZONE', 'UTC'),
        prefix='tz',
        **kwargs,
    )


@auth.route('/settings', methods=['GET', 'POST'])
@login_required
def settings():
    """User settings page."""
    form = ChangePasswordForm()
    tz_form = _timezone_form(data={'timezone': current_user.timezone or ''})

    if form.validate_on_submit():
        # Verify current password
        if not current_user.check_password(form.current_password.data):
            flash('Current password is incorrect', 'error')
            return render_template('auth/settings.html', form=form, tz_form=tz_form)

        try:
            # Update password
            current_user.set_password(form.new_password.data)
            db.session.commit()

            logger.info(f'User {current_user.username} changed their password')
            flash('Password changed successfully', 'success')
            return redirect(url_for('auth.settings'))

        except Exception as e:
            db.session.rollback()
            logger.error(f'Error changing password for user {current_user.username}: {e}')
            flash('An error occurred while changing your password. Please try again.', 'error')

    return render_template('auth/settings.html', form=form, tz_form=tz_form)


@auth.route('/settings/timezone', methods=['POST'])
@login_required
def update_timezone():
    """Save the user's timezone and re-register their cron schedules in it."""
    tz_form = _timezone_form()
    if not tz_form.validate_on_submit():
        flash('Please choose a valid timezone.', 'error')
        return redirect(url_for('auth.settings'))

    new_tz = tz_form.timezone.data or None
    if new_tz == current_user.timezone:
        flash('Timezone unchanged.', 'info')
        return redirect(url_for('auth.settings'))

    try:
        current_user.timezone = new_tz
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        logger.error(f'Error updating timezone for user {current_user.username}: {e}')
        flash('Failed to update timezone.', 'error')
        return redirect(url_for('auth.settings'))

    rescheduled = 0
    try:
        from app.scheduler import scheduler
        rescheduled = scheduler.reschedule_user_jobs(current_user.id)
    except Exception as e:
        logger.error(f'Failed to reschedule agents after timezone change: {e}')

    logger.info(f'User {current_user.username} set timezone to {new_tz or "system default"}')
    msg = f'Timezone set to {new_tz or "system default"}.'
    if rescheduled:
        msg += f' {rescheduled} scheduled agent(s) updated.'
    flash(msg, 'success')
    return redirect(url_for('auth.settings'))


@auth.route('/api/user/theme', methods=['POST'])
@login_required
def update_theme():
    """API endpoint to update user theme preference."""
    try:
        data = request.get_json()
        if not data:
            return jsonify({'error': 'No data provided'}), 400

        theme = data.get('theme')

        # Validate theme value
        valid_themes = ['light', 'dark', 'system', None]
        if theme not in valid_themes:
            return jsonify({'error': 'Invalid theme value. Must be "light", "dark", "system", or null'}), 400

        # Update user theme preference
        current_user.theme_preference = theme
        db.session.commit()

        logger.info(f'User {current_user.username} updated theme preference to: {theme}')
        return jsonify({'success': True, 'theme': theme}), 200

    except Exception as e:
        db.session.rollback()
        logger.error(f'Error updating theme preference: {e}')
        return jsonify({'error': 'Failed to update theme preference'}), 500
