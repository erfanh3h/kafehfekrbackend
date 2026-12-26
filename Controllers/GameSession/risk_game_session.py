import asyncio
from Controllers.GameSession.base_multiplayer_game_session import BaseMultiplayerGameSession
from Entities.Games.Risk import RiskGameClass
from Entities.Games.Risk.Models.models import RiskGameState
from Entities.Games.game_types import GameTypesEnum
from Entities.RewardManagerClass import GameScoreTypesEnum
from Entities.Games.wait_times import Risk_Turn_Time, Start_Game_Time, Risk_Pass_Time
from Commons.static_functions import safe_run_async, make_command_json
from Commons import commands


class RiskGameSession(BaseMultiplayerGameSession):
    def __init__(self, game_id: str, game_type, game_score_type):
        super().__init__(game_id, game_type, game_score_type)
        self._combat_token: int = 0
        self._first_turn_started: bool = False

    def start_game_timer(self):
        # In Classic Rank, Risk is strictly a 2-player match against an AI bot.
        # In Lobby, player count is based on the lobby creator's selection (len(self.gamers)).
        if self.game_score_type == GameScoreTypesEnum.CLASSIC_RANK:
            count = 2
        else:
            count = max(2, min(4, len(self.gamers)))
        self.game_controller = RiskGameClass(send_data_function=self.send_command, players_count=count)
        self.game_type = GameTypesEnum.RISK
        super().start_game_timer()

    async def send_private_command(self, command_id, command_data, gamer_id):
        data = self.find_gamer_from_gamer_id(gamer_id)
        if data is not None and data.socket_id:
            from Entities.SocketIOManagerClass import send_private_command
            await send_private_command(
                command=make_command_json(id=command_id, data=command_data),
                socket_id=data.socket_id,
                game_id=self.game_id,
            )

    async def _sync_all_private_user_data_async(self):
        from Entities.SocketIOManagerClass import send_private_command
        for index, gamer in enumerate(self.gamers):
            if gamer.socket_id:
                p_idx = (gamer.gamer_id - 1) if gamer.gamer_id > 0 else index
                await send_private_command(
                    command=make_command_json(
                        id=commands.User_Data,
                        data=self.game_controller.get_user_private_game_data(p_idx),
                    ),
                    socket_id=gamer.socket_id,
                    game_id=self.game_id,
                )

    def _sync_all_private_user_data(self):
        safe_run_async(self._sync_all_private_user_data_async())

    def send_game_data(self, function):
        self._first_turn_started = False
        self.game_controller.game_state = RiskGameState.DRAW
        game_data = {'gamers': [], 'game_data': self.game_controller.get_game_data()}
        for gamer in self.gamers:
            game_data['gamers'].append(gamer.to_json())

        from Entities.SocketIOManagerClass import send_command
        safe_run_async(
            send_command(command=make_command_json(id=commands.Game_Data, data=game_data), game_id=self.game_id)
        )
        self._sync_all_private_user_data()
        self.timer.start(Start_Game_Time, self._start_first_turn)

    def _start_first_turn(self):
        if self.is_game_finished or self.check_finish_game():
            return
        if self._first_turn_started:
            return
        self._first_turn_started = True
        self.game_controller.game_state = RiskGameState.DRAW
        from Entities.SocketIOManagerClass import send_command
        turn_payload = {
            'turn': self.game_controller.current_turn,
            'game_state': self.game_controller.game_state.value,
        }
        safe_run_async(
            send_command(
                command=make_command_json(id=commands.Start_Game, data=turn_payload),
                game_id=self.game_id,
            )
        )
        safe_run_async(
            send_command(
                command=make_command_json(id=commands.Draw_Card, data=turn_payload),
                game_id=self.game_id,
            )
        )
        self.timer.start(Risk_Turn_Time, self.on_turn_timeout)
        self._sync_timer_pause_state()

    def _build_surrender_payload(self, gamer_id: int, reason: str = "surrender") -> dict:
        payload = {"gamer_id": gamer_id}
        if reason == "afk":
            payload["reason"] = "afk"
        if self.game_controller is not None:
            payload["players_data"] = [p.to_global_json() for p in self.game_controller.players_data]
            payload["tokens"] = list(self.game_controller.tokens)
            payload["continents"] = len(self.game_controller.continents)
            payload["strategies"] = len(self.game_controller.strategies)
            payload["active_player_indexes"] = list(self.game_controller.active_player_indexes)
        return payload

    def _on_player_eliminated(self, gamer_id: int, reason: str, state_changed: bool, was_turn: bool):
        self._first_turn_started = True
        self._sync_all_private_user_data()
        aborted_atk = getattr(self.game_controller, "last_surrender_aborted_attack", None)
        if self.game_controller is not None:
            self.game_controller.last_surrender_aborted_attack = None
        if aborted_atk is not None:
            self._combat_token += 1
            safe_run_async(self._broadcast_battle_result(aborted_atk))
        elif was_turn:
            self._combat_token += 1
            self.timer.stop(False)
            self.send_current_turn()
        else:
            self._sync_timer_pause_state()

    def send_reconnect_data(self, socket_id):
        if not self.is_game_running or self.game_controller is None:
            return
        gamer_data = self.find_gamer_from_socket(socket_id)
        p_idx = (
            (gamer_data.gamer_id - 1)
            if (gamer_data is not None and gamer_data.gamer_id > 0)
            else max(0, self.game_controller.current_turn - 1)
        )
        reconnect_data = {'gamers': [g.to_json() for g in self.gamers]}
        reconnect_data['game_data'] = self.game_controller.get_game_data()
        reconnect_data['game_type'] = 'Risk'
        reconnect_data['game_data']['game_type'] = 'Risk'
        reconnect_data['user_data'] = self.game_controller.get_user_private_game_data(p_idx)
        if self.timer.is_user_turn:
            reconnect_data['timer_data'] = {'is_user_turn': True, 'time': self.timer.counter + 1}
        else:
            reconnect_data['timer_data'] = {'is_user_turn': False, 'time': 0}

        from Entities.SocketIOManagerClass import send_private_command
        safe_run_async(
            send_private_command(
                command=make_command_json(id=commands.Reconnect_Data, data=reconnect_data),
                socket_id=socket_id,
                game_id=self.game_id,
            )
        )
        safe_run_async(
            send_private_command(
                command=make_command_json(id=commands.User_Data, data=reconnect_data['user_data']),
                socket_id=socket_id,
                game_id=self.game_id,
            )
        )

    async def _broadcast_battle_result(self, battle_res: dict):
        if not battle_res:
            return
        self.timer.stop(False)
        is_ended = bool(self.game_controller.is_game_finished or self.game_controller.check_game_ended())
        payload = dict(battle_res)
        payload["players_data"] = [p.to_global_json() for p in self.game_controller.players_data]
        payload["tokens"] = list(self.game_controller.tokens)
        payload["token_events"] = list(getattr(self.game_controller, "last_token_events", []))
        payload["continents"] = len(self.game_controller.continents)
        payload["strategies"] = len(self.game_controller.strategies)
        payload["game_state"] = self.game_controller.game_state.value
        payload["attacked_this_turn"] = bool(self.game_controller.attacked_this_turn)
        payload["is_game_finished"] = is_ended
        payload["winner"] = self.game_controller.get_game_winner() if is_ended else 0
        await self._sync_all_private_user_data_async()
        await self.send_command(commands.Roll_Result, payload)
        if is_ended:
            self.timer.start(2, self.check_finish_game)
            return
        self.timer.start(Risk_Turn_Time, self.on_turn_timeout)
        self._sync_timer_pause_state()

    async def command_received(self, data, socket_id):
        gamer_id = await super().command_received(data, socket_id)
        if gamer_id is None:
            return

        is_selection_correct = self.game_controller.check_authority(data, gamer_id)
        if not is_selection_correct:
            return

        self.game_controller.is_current_turn_played = True
        cmd_id = data['id']
        payload = data.get('data') if isinstance(data.get('data'), dict) else data

        try:
            await self._handle_risk_command(cmd_id, data, payload, gamer_id)
        except Exception as exc:
            print(f"[RiskGameSession] Error handling cmd={cmd_id} game_id={self.game_id} gamer={gamer_id}: {exc}")
            if not self.is_game_finished:
                self.timer.start(Risk_Turn_Time, self.on_turn_timeout)
                self._sync_timer_pause_state()

    async def _handle_risk_command(self, cmd_id, data, payload, gamer_id):
        if cmd_id == commands.Draw_Card:
            self._first_turn_started = True
            draw_type = payload.get('draw_type', data.get('draw_type', 3))
            draw_result = await self.game_controller.recieve_data(cmd_id, data, gamer_id)
            self.timer.stop(False)
            token_events = list(getattr(self.game_controller, 'last_token_events', []))
            self.game_controller.last_token_events = []
            public_drawn_continents = [
                c for c in (draw_result or [])
                if c in ("Asia", "NorthAmerica", "Europe", "Africa", "Australia", "SouthAmerica")
            ]
            is_ended, winner_id = self.game_controller.check_end_game()
            await self.send_command(
                commands.Draw_Result,
                {
                    'gamer_id': gamer_id,
                    'draw_type': draw_type,
                    'drawn_continents': public_drawn_continents,
                    'new_data': self.game_controller.players_data[gamer_id - 1].to_global_json(),
                    'players_data': [p.to_global_json() for p in self.game_controller.players_data],
                    'tokens': list(self.game_controller.tokens),
                    'token_events': token_events,
                    'continents': len(self.game_controller.continents),
                    'strategies': len(self.game_controller.strategies),
                    'game_state': self.game_controller.game_state.value,
                    'is_game_finished': bool(is_ended),
                    'winner': int(winner_id) if is_ended else 0,
                },
            )
            await self.send_private_command(
                commands.Draw_Result_Private,
                {
                    'data': draw_result,
                    'draw_type': draw_type,
                    'new_user_data': self.game_controller.get_user_private_game_data(gamer_id - 1),
                    'continents': len(self.game_controller.continents),
                    'strategies': len(self.game_controller.strategies),
                },
                gamer_id,
            )
            if is_ended:
                self.timer.start(2, self.check_finish_game)
                return
            self.timer.start(Risk_Turn_Time, self.on_turn_timeout)
            self._sync_timer_pause_state()

        elif cmd_id == commands.Pass_Turn:
            draw_result = await self.game_controller.recieve_data(cmd_id, data, gamer_id)
            await self.pass_turn(draw_result, gamer_id)

        elif cmd_id == commands.Declare_Attack:
            ok = await self.game_controller.recieve_data(cmd_id, data, gamer_id)
            if not ok:
                return
            src_c = payload.get('source_continent', data.get('source_continent'))
            tgt_c = payload.get('target_continent', data.get('target_continent'))
            tgt_idx = int(payload.get('target_index', data.get('target_index')))
            self.timer.stop(False)
            await self.send_command(
                commands.Declare_Attack,
                {
                    'gamer_id': gamer_id,
                    'source_continent': src_c,
                    'target_continent': tgt_c,
                    'target_index': tgt_idx,
                    'attacker_canon_bonus': self.game_controller.attack_handler.attacker_canon_bonus,
                    'active_attack': self.game_controller.attack_handler.to_active_dict(),
                    'attacked_this_turn': True,
                    'continents': len(self.game_controller.continents),
                    'strategies': len(self.game_controller.strategies),
                    'game_state': self.game_controller.game_state.value,
                },
            )
            self.timer.start(Risk_Turn_Time, self.on_turn_timeout)
            self._sync_timer_pause_state()

        elif cmd_id == commands.AttackerArmy:
            total_committed = await self.game_controller.recieve_data(cmd_id, data, gamer_id)
            self.timer.stop(False)
            await self._sync_all_private_user_data_async()
            await self.send_command(
                commands.AttackerArmy,
                {
                    'gamer_id': gamer_id,
                    'count': total_committed,
                    'target_index': self.game_controller.attack_handler.target_id,
                    'active_attack': self.game_controller.attack_handler.to_active_dict(),
                    'players_data': [p.to_global_json() for p in self.game_controller.players_data],
                    'continents': len(self.game_controller.continents),
                    'strategies': len(self.game_controller.strategies),
                    'game_state': self.game_controller.game_state.value,
                },
            )
            self.timer.start(Risk_Turn_Time, self.on_turn_timeout)
            self._sync_timer_pause_state()

        elif cmd_id in (commands.DefenderArmy, getattr(commands, "Cancel_Attack", "CancelAttack")):
            battle_res = await self.game_controller.recieve_data(cmd_id, data, gamer_id)
            if isinstance(battle_res, dict):
                await self._broadcast_battle_result(battle_res)

        elif cmd_id == commands.QuestArmy:
            added = await self.game_controller.recieve_data(cmd_id, data, gamer_id)
            if added <= 0:
                return
            q_type = str(payload.get('type', data.get('type', 'Attacker')))
            side_norm = 'Defender' if q_type.strip().lower() == 'defender' else 'Attacker'
            await self._sync_all_private_user_data_async()
            await self.send_command(
                commands.QuestArmy,
                {
                    'gamer_id': gamer_id,
                    'supporter_id': gamer_id,
                    'type': side_norm,
                    'count': added,
                    'attacker_army': self.game_controller.attack_handler.source_army,
                    'defender_army': self.game_controller.attack_handler.target_army,
                    'active_attack': self.game_controller.attack_handler.to_active_dict(),
                    'game_state': self.game_controller.game_state.value,
                    'players_data': [p.to_global_json() for p in self.game_controller.players_data],
                    'continents': len(self.game_controller.continents),
                    'strategies': len(self.game_controller.strategies),
                },
            )

        elif cmd_id in (commands.Attack, commands.Roll_Dice):
            battle_res = await self.game_controller.recieve_data(cmd_id, data, gamer_id)
            if isinstance(battle_res, dict):
                await self._broadcast_battle_result(battle_res)

        elif cmd_id in (getattr(commands, "Use_Strategy", "UseStrategy"), commands.Select_Peace):
            effect = await self.game_controller.recieve_data(cmd_id, data, gamer_id)
            if not effect:
                return
            is_ended = bool(self.game_controller.is_game_finished or self.game_controller.check_game_ended())
            effect_payload = dict(effect)
            effect_payload["players_data"] = [p.to_global_json() for p in self.game_controller.players_data]
            effect_payload["tokens"] = list(self.game_controller.tokens)
            effect_payload["token_events"] = list(getattr(self.game_controller, "last_token_events", []))
            effect_payload["continents"] = len(self.game_controller.continents)
            effect_payload["strategies"] = len(self.game_controller.strategies)
            effect_payload["game_state"] = self.game_controller.game_state.value
            effect_payload["active_attack"] = self.game_controller.attack_handler.to_active_dict()
            effect_payload["attacked_this_turn"] = self.game_controller.attacked_this_turn
            effect_payload["pending_attacker_canon_bonus"] = self.game_controller.pending_attacker_canon_bonus
            effect_payload["is_game_finished"] = is_ended
            effect_payload["winner"] = self.game_controller.get_game_winner() if is_ended else 0
            await self._sync_all_private_user_data_async()
            await self.send_command(getattr(commands, "Strategy_Result", "StrategyResult"), effect_payload)
            if effect.get("attack_canceled") and self.game_controller.attack_handler.last_battle_result:
                await asyncio.sleep(0.35)
                await self._broadcast_battle_result(self.game_controller.attack_handler.last_battle_result)
                return
            if is_ended:
                self.timer.stop(False)
                self.timer.start(2, self.check_finish_game)
                return
            # Refresh turn timer on active combat tactic plays (e.g., Defender playing Canon/Army during defense)
            self.timer.stop(False)
            self.timer.start(Risk_Turn_Time, self.on_turn_timeout)
            self._sync_timer_pause_state()

    def on_turn_timeout(self):
        if self.is_game_finished or self.check_finish_game():
            return
        state = self.game_controller.game_state
        cur_turn = self.game_controller.current_turn

        # 1. If player timed out in DRAW phase, auto-draw 1 Continent + 1 Strategy and pass turn
        if state in (RiskGameState.STARTGAME, RiskGameState.DRAW):
            self._first_turn_started = True
            drawn_timeout = self.game_controller.draw_handler.draw_card(3, cur_turn - 1)
            public_drawn_continents = [
                c for c in (drawn_timeout or [])
                if c in ("Asia", "NorthAmerica", "Europe", "Africa", "Australia", "SouthAmerica")
            ]
            self.game_controller.game_state = RiskGameState.SELECTACTION
            is_ended, winner_id = self.game_controller.check_end_game()
            token_events = list(getattr(self.game_controller, 'last_token_events', []))
            self.game_controller.last_token_events = []
            self._sync_all_private_user_data()
            safe_run_async(
                self.send_command(
                    commands.Draw_Result,
                    {
                        'gamer_id': cur_turn,
                        'draw_type': 3,
                        'drawn_continents': public_drawn_continents,
                        'new_data': self.game_controller.players_data[cur_turn - 1].to_global_json(),
                        'players_data': [p.to_global_json() for p in self.game_controller.players_data],
                        'tokens': list(self.game_controller.tokens),
                        'token_events': token_events,
                        'continents': len(self.game_controller.continents),
                        'strategies': len(self.game_controller.strategies),
                        'game_state': self.game_controller.game_state.value,
                        'is_game_finished': bool(is_ended),
                        'winner': int(winner_id) if is_ended else 0,
                    },
                )
            )
            if is_ended:
                self.timer.start(2, self.check_finish_game)
                return
            safe_run_async(self.pass_turn([], cur_turn))
            return

        # 2. If Attacker timed out in DECLAREATTACK or ATTACKERARMY, commit 0 armies and give Defender their turn
        if self.game_controller.attack_handler.is_attack_active and state in (
            RiskGameState.DECLAREATTACK,
            RiskGameState.ATTACKERARMY,
        ):
            self.game_controller.attack_handler.add_attacker_army(0, cur_turn)
            self.game_controller.game_state = RiskGameState.DEFENDERARMY
            safe_run_async(
                self.send_command(
                    commands.AttackerArmy,
                    {
                        'gamer_id': cur_turn,
                        'count': 0,
                        'target_index': self.game_controller.attack_handler.target_id,
                        'active_attack': self.game_controller.attack_handler.to_active_dict(),
                        'players_data': [p.to_global_json() for p in self.game_controller.players_data],
                        'continents': len(self.game_controller.continents),
                        'strategies': len(self.game_controller.strategies),
                        'game_state': self.game_controller.game_state.value,
                    },
                )
            )
            self.timer.start(Risk_Turn_Time, self.on_turn_timeout)
            self._sync_timer_pause_state()
            return

        # 3. If Defender timed out during DEFENDERARMY, auto-resolve first combat round
        if self.game_controller.attack_handler.is_attack_active and state == RiskGameState.DEFENDERARMY:
            battle_res = self.game_controller.attack_handler.resolve_attack()
            safe_run_async(self._broadcast_battle_result(battle_res))
            return

        # 4. If Attacker timed out during ongoing ATTACK (after first roll), stop attack and pass turn
        if self.game_controller.attack_handler.is_attack_active and state == RiskGameState.ATTACK:
            self.game_controller.attack_handler.stop_attack()
            safe_run_async(self.pass_turn([], cur_turn))
            return

        # 5. Otherwise in SELECTACTION, auto-pass turn
        draw_res = (
            self.game_controller.draw_handler.draw_card(4, cur_turn - 1)
            if not self.game_controller.attacked_this_turn
            else []
        )
        safe_run_async(self.pass_turn(draw_res, cur_turn))

    def send_current_turn(self):
        if self.check_finish_game():
            return
        self.game_controller.change_turn()
        from Entities.SocketIOManagerClass import send_command
        safe_run_async(
            send_command(
                command=make_command_json(
                    id=commands.Draw_Card,
                    data={
                        'turn': self.game_controller.current_turn,
                        'game_state': self.game_controller.game_state.value,
                        'continents': len(self.game_controller.continents),
                        'strategies': len(self.game_controller.strategies),
                    },
                ),
                game_id=self.game_id,
            )
        )
        self.timer.start(Risk_Turn_Time, self.on_turn_timeout)
        self._sync_timer_pause_state()

    def send_dice(self):
        from Entities.SocketIOManagerClass import send_command
        safe_run_async(
            send_command(
                command=make_command_json(id=commands.Roll_Result, data={'dice': self.game_controller.current_dice}),
                game_id=self.game_id,
            )
        )

    async def pass_turn(self, draw_result, gamer_id):
        self.timer.stop(False)
        p_idx = max(0, min(len(self.game_controller.players_data) - 1, gamer_id - 1))
        if draw_result:
            await self.send_private_command(
                commands.Draw_Result_Private,
                {
                    'data': draw_result,
                    'draw_type': 4,
                    'new_user_data': self.game_controller.get_user_private_game_data(p_idx),
                    'continents': len(self.game_controller.continents),
                    'strategies': len(self.game_controller.strategies),
                },
                gamer_id,
            )
        await self.send_command(
            commands.Pass_Turn,
            {
                'gamer_index': p_idx,
                'gamer_id': gamer_id,
                'drew_bonus_strategy': bool(draw_result),
                'new_data': self.game_controller.players_data[p_idx].to_global_json(),
                'players_data': [p.to_global_json() for p in self.game_controller.players_data],
                'tokens': list(self.game_controller.tokens),
                'continents': len(self.game_controller.continents),
                'strategies': len(self.game_controller.strategies),
            },
        )
        if self.check_finish_game():
            return
        await asyncio.sleep(0.55)
        if self.is_game_finished or self.check_finish_game():
            return
        self.send_current_turn()
