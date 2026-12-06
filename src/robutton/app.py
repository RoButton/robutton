import logging
from datetime import timedelta
from typing import Any

import bcrypt
from flask import Flask, request
from flask.logging import create_logger
from flask.views import MethodView
from flask_jwt_extended import JWTManager, create_access_token, jwt_required
from flask_smorest import Api, Blueprint, abort
from switchbotpy import (
    Action,
    ActionStatus,
    Bot,
    StandardTimer,
    SwitchbotError,
)
from werkzeug.middleware.proxy_fix import ProxyFix

from robutton import lookup, secret_store
from robutton.configmodule import Config
from robutton.scan import scan_for_bots
from robutton.schema import (
    ActionSchema,
    BotListSchema,
    BotPasswordSchema,
    BotSchema,
    LoginSchema,
    PatchTimerSchema,
    TimerSchema,
)

app = Flask('switchbot_api')
app.config.from_object(Config())

api = Api(app)
api.spec.components.security_scheme('bearerAuth', {'type': 'http', 'scheme': 'bearer', 'bearerFormat': 'JWT'})

jwt = JWTManager(app)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)
LOG = create_logger(app)

# log level of the app and of switchbotpy (BLE) follows gunicorn --log-level (gunicorn_log_level in ansible)
gunicorn_logger = logging.getLogger('gunicorn.error')
LOG.setLevel(gunicorn_logger.level)
# switchbotpy logs as switchbotpy.<module>: send it to gunicorn's handlers (journald)
switchbotpy_logger = logging.getLogger('switchbotpy')
switchbotpy_logger.setLevel(gunicorn_logger.level)
switchbotpy_logger.handlers = gunicorn_logger.handlers
switchbotpy_logger.propagate = False  # no second copy via other handlers on the root logger

def connect(bot_id: int):
    LOG.debug("connect to bot: %s", bot_id)

    # find mac address in db
    device = lookup.find_device_by_id(bot_id=bot_id)

    if device is None:
        LOG.warning("bot not found: %s", bot_id)
        abort(404, message="bot not found")

    # create bot
    bot = Bot(bot_id=device['id'], mac=device['mac'], name=device['name'])

    # bots without a password work without one; if the bot has one but none is stored,
    # the bot refuses the command (device_encrypted, see handle_switchbot_error)
    pw = secret_store.get_bot_password(device['mac'])
    if pw:
        bot.encrypted(pw)
    return bot

def handle_switchbot_error(error: SwitchbotError):
    if error.switchbot_action_status == ActionStatus.wrong_password:
        abort(403, message="wrong bot password stored: update it with PATCH /bot/<id> {\"password\": ...}")
    elif error.switchbot_action_status == ActionStatus.device_encrypted:
        abort(403, message="the bot has a password: store it with PATCH /bot/<id> {\"password\": ...}")
    else:
        abort(503, message=str(error) + ": please retry")

def update_timer(bot: Bot, timer_id: int, update_data: dict[str, Any]):

    try:
        timer, num_timer = bot.get_timer(idx=timer_id)

        if timer is None:
            abort(404, message="timer not found")

        data = timer.to_dict()

        for field in ["action", "enabled", "weekdays", "hour", "min"]:
            if field in update_data:
                data[field] = update_data[field]

        timer_updated = StandardTimer(action=Action[data["action"]],
                                    enabled=data["enabled"],
                                    weekdays=data["weekdays"],
                                    hour=data["hour"],
                                    min=data["min"])

        bot.set_timer(timer_updated, idx=timer_id, num_timer=num_timer)

    except SwitchbotError as e:
        handle_switchbot_error(e)

    t = timer_updated.to_dict(timer_id=timer_id)
    LOG.debug("updated timer: %s", t)

    return t


blbs = Blueprint(
    'bots', 'bots', url_prefix=app.config['BASE_URL'] + '/bots',
    description='Operations on bots'
)


@blbs.route('')
class BotListAPI(MethodView):

    @jwt_required()
    @blbs.response(200, BotListSchema(many=True), description="A list of switchbots")
    @blbs.doc(security=[{"bearerAuth":[]}])
    def get(self):
        """List available switchbots

        Return all switchbots within BLE range
        """

        return scan_for_bots(LOG)


blb = Blueprint(
    'bot', 'bot', url_prefix=app.config['BASE_URL'] + '/bot',
    description='Operations on a bot'
)

@blb.route('/<int:bot_id>')
class BotAPI(MethodView):

    @jwt_required()
    @blb.response(200, BotSchema, description="A switchbot")
    @blb.doc(security=[{"bearerAuth":[]}])
    def get(self, bot_id: int):
        """Find bot settings by id

        Return bot settings based on id, obtained via communicating to the bot via BLE.
        """
        bot = connect(bot_id=bot_id)

        # communicate with bot to get settings
        try:
            d = bot.get_settings()
        except SwitchbotError as e:
            handle_switchbot_error(e)

        d["id"] = bot.bot_id
        d["mac"] = bot.mac
        d["name"] = bot.name

        LOG.debug("bot settings: %s", d)

        return d

    @jwt_required()
    @blb.arguments(BotSchema)
    @blb.response(200, BotSchema, description="An updated switchbot")
    @blb.doc(security=[{"bearerAuth":[]}])
    def patch(self, update_data: dict[str, Any], bot_id: int):
        """Update bot settings by id

        Update bot settings (password, device name, hold time, mode) by id
        (password not set on switchbot but instead this password is only
        used for the encrypted communication with the bot)
        """

        LOG.debug("update data: %s", update_data)

        if 'password' in update_data:
            device = lookup.find_device_by_id(bot_id=bot_id)
            if device is None:
                abort(404, message="bot not found")
            secret_store.set_bot_password(device['mac'], update_data['password'])

        bot = connect(bot_id=bot_id)

        try:
            if 'name' in update_data:
                lookup.set_device_name(bot_id=bot_id, name=update_data['name'])

            if 'hold_seconds' in update_data:
                bot.set_hold_time(sec= update_data['hold_seconds'])

            if ('dual_state_mode' in update_data) or ('inverse_direction' in update_data):

                if not ('dual_state_mode' in update_data and 'inverse_direction' in update_data):
                    # if not both are set, need to query the bot for the current setting
                    d = bot.get_settings()
                    dual_state = d["dual_state_mode"]
                    inverse_direction = d["inverse_direction"]

                if 'dual_state_mode' in update_data:
                    dual_state = update_data['dual_state_mode']

                if 'inverse_direction' in update_data:
                    inverse_direction = update_data['inverse_direction']

                bot.set_mode(dual_state=dual_state, inverse=inverse_direction)


            d  = self.get(bot_id=bot_id)
            LOG.debug("updated bot settings: %s", d)

        except SwitchbotError as e:
            handle_switchbot_error(e)

        return d


blts = Blueprint(
    'timers', 'timers', url_prefix=app.config['BASE_URL'] + '/bot/<int:bot_id>/timers',
    description='Operations on timers'
)

@blts.route('')
class TimerListAPI(MethodView):

    @jwt_required()
    @blts.response(200, TimerSchema(many=True), description="A list of timers")
    @blts.doc(security=[{"bearerAuth":[]}])
    def get(self, bot_id: int):
        """List all timers of a bot based on id

        Return timers of a bot based on id
        """
        bot = connect(bot_id=bot_id)
        result = []
        try:
            timers = bot.get_timers()
        except SwitchbotError as e:
            handle_switchbot_error(e)

        for i, timer in enumerate(timers):
            t = timer.to_dict(timer_id=i)
            LOG.debug("timer %d: %s", i, t)
            result.append(t)
        return result

    @jwt_required()
    @blts.arguments(TimerSchema)
    @blts.response(201, TimerSchema, description="A timer created")
    @blts.doc(security=[{"bearerAuth":[]}])
    def post(self, new_data: dict[str, Any], bot_id: int):
        """Add timer to a bot based on id

        Provide timer data to create a new timer for a bot identified by id.
        """
        LOG.debug("new data: %s", new_data)

        bot = connect(bot_id=bot_id)
        try:
            timers = bot.get_timers()

            n_timer = len(timers)

            if n_timer >= 5:
                abort(400, message="no support for more than 5 timers")

            timer = StandardTimer(action=Action[new_data["action"]],
                                    enabled=new_data["enabled"],
                                    weekdays=new_data["weekdays"],
                                    hour=new_data["hour"],
                                    min=new_data["min"])

            timers.append(timer)
            bot.set_timers(timers)

        except SwitchbotError as e:
            handle_switchbot_error(e)

        t = timer.to_dict(timer_id=n_timer)
        LOG.debug("new timer: %s", t)
        return t


    @jwt_required()
    @blts.arguments(PatchTimerSchema(many=True))
    @blts.response(200, TimerSchema(many=True), description="Timers updated")
    @blts.doc(security=[{"bearerAuth":[]}])
    def patch(self, update_data: list[dict[str, Any]], bot_id: int):
        """Update multiple timers of bot identified by id

        Provide a list of json objects each containing a timer id to patch the respective timers
        """
        LOG.debug("update data: %s", str(update_data))
        updated_timers = []
        bot = connect(bot_id=bot_id)
        for timer_data in update_data:
            timer_id = timer_data['id']
            del timer_data['id']
            t = update_timer(bot=bot, timer_id=timer_id, update_data=timer_data)
            updated_timers.append(t)

        return updated_timers

blta = Blueprint(
    'timer', 'timer', url_prefix= app.config['BASE_URL'] + '/bot/<int:bot_id>/timer',
    description='Operations on a timer'
)

@blta.route('/<int:timer_id>')
class TimerAPI(MethodView):

    @jwt_required()
    @blta.arguments(TimerSchema(partial=True))
    @blta.response(200, TimerSchema, description="A timer")
    @blta.doc(security=[{"bearerAuth":[]}])
    def patch(self, update_data: dict[str, Any], bot_id: int, timer_id: int):
        """Update a timer by id of a bot identified by id

        Provide timer data to update a new timer of a bot identified by id.
        """
        LOG.debug("timer update data: %s", update_data)

        if timer_id < 0 or timer_id > 4:
            abort(404, message="timer not found")
        bot = connect(bot_id=bot_id)
        t = update_timer(bot=bot, timer_id=timer_id, update_data=update_data)
        return t

    @jwt_required()
    @blta.response(204, description="OK")
    @blta.doc(security=[{"bearerAuth":[]}])
    def delete(self, bot_id: int, timer_id: int):
        """Delete a timer by id of a bot identified by id

        Delete a timer by id of a bot identified by id
        """

        bot = connect(bot_id=bot_id)

        try:
            timers = bot.get_timers()

            if timer_id >= len(timers):
                abort(404, message="timer not found")

            del timers[timer_id]

            bot.set_timers(timers)

        except SwitchbotError as e:
            handle_switchbot_error(e)


blas = Blueprint(
    'actions', 'actions', url_prefix=app.config['BASE_URL'] + '/bot/<int:bot_id>/actions',
    description='Operations on actions'
)

@blas.route('')
class ActionListAPI(MethodView):

    @jwt_required()
    @blas.arguments(ActionSchema)
    @blas.response(204, description="OK")
    @blas.doc(security=[{"bearerAuth":[]}])
    def post(self, new_data: dict[str, Any], bot_id: int):
        """Perform an Action (Press, Turn On, Turn Off) on a bot by id

        Perform an Action (Press, Turn On, Turn Off) on a bot identified by id.
        """

        bot = connect(bot_id=bot_id)
        try:
            if new_data['action'] == "press":
                bot.press()
                LOG.info("bot pressed")
            elif new_data['action'] == "turn_on":
                bot.switch(switch_on=True)
                LOG.info("bot turned on")
            elif new_data['action'] == "turn_off":
                bot.switch(switch_on=False)
                LOG.info("bot turned off")
            else:
                abort(400, message="unknown action")
        except SwitchbotError as e:
            handle_switchbot_error(e)

blpw = Blueprint(
    'password', 'password', url_prefix=app.config['BASE_URL'] + '/bot/<int:bot_id>/password',
    description='Password on the bot'
)

def _bot_accepts_password(device: dict[str, Any], password: str) -> bool:
    probe = Bot(bot_id=device['id'], mac=device['mac'], name=device['name'])
    probe.encrypted(password)
    try:
        probe.get_settings()
        return True
    except SwitchbotError:
        return False

@blpw.route('')
class BotPasswordAPI(MethodView):

    @jwt_required()
    @blpw.arguments(BotPasswordSchema)
    @blpw.response(204, description="password set on the bot and stored")
    @blpw.doc(security=[{"bearerAuth":[]}])
    def put(self, data: dict[str, Any], bot_id: int):
        """Set or change the password on a bot by id

        Sets the password on the bot itself (like the SwitchBot app does) and stores it for all
        further commands. The current password is the stored one, unless current_password is given
        (if the stored one is missing or out of date). Removing the password is not supported:
        a bot without password can be controlled by anyone in BLE range.
        """
        device = lookup.find_device_by_id(bot_id=bot_id)
        if device is None:
            abort(404, message="bot not found")

        new_password = data['new_password']
        current_password = data.get('current_password') or secret_store.get_bot_password(device['mac'])

        bot = Bot(bot_id=device['id'], mac=device['mac'], name=device['name'])
        if current_password:
            bot.encrypted(current_password)

        try:
            bot.set_password(new_password)
        except SwitchbotError as e:
            status = e.switchbot_action_status
            # the command was sent but the answer got lost: the bot may use the new password already
            if status == ActionStatus.unable_resp and _bot_accepts_password(device, new_password):
                LOG.warning("bot %s: no answer to set password, but the new password works", bot_id)
            elif status == ActionStatus.device_encrypted:
                abort(403, message="bot has a password: provide current_password")
            else:
                handle_switchbot_error(e)

        secret_store.set_bot_password(device['mac'], new_password)
        LOG.info("bot %s: password changed", bot_id)


bll = Blueprint(
    'login', 'login', url_prefix=app.config['BASE_URL'] + '/login',
    description='Login'
)

@bll.route('')
class LoginAPI(MethodView):

    # rate limited by nginx (limit_req, see ansible/templates/nginx_switchbot.j2)

    @bll.arguments(LoginSchema)
    @bll.response(201, LoginSchema, description="token created")
    def post(self, new_data: dict[str, Any]):
        """Obtain bearer token

        Obtain a bearer token by providing a valid login password
        """

        LOG.info("login of remote address: %s", request.remote_addr)  # client ip (ProxyFix)

        # bcrypt only uses the first 72 bytes and bcrypt>=5 raises on longer input
        candidate = new_data['password'].encode('utf-8')[:72]

        if not bcrypt.checkpw(candidate, app.config['LOGIN_PASSWORD_HASH'].encode('utf-8')):
            abort(400, message='Password is incorrect.')

        access_token = create_access_token(identity=new_data['name'], expires_delta=timedelta(hours=app.config['JWT_TOKEN_EXPIRE_HOURS']))

        return {'name': new_data['name'], 'token': access_token}


api.register_blueprint(blbs)
api.register_blueprint(blb)
api.register_blueprint(blts)
api.register_blueprint(blta)
api.register_blueprint(blas)
api.register_blueprint(blpw)
api.register_blueprint(bll)
