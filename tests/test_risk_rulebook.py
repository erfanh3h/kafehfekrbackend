import asyncio
import os
import sys
import unittest
from unittest.mock import AsyncMock, patch

BACKEND_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)

from Commons import commands
from Entities.Games.Risk import RiskGameClass
from Entities.Games.Risk.Models.models import RiskContinentModel, RiskGameState, RiskStrategyModel


def _new_game(players_count: int = 2) -> RiskGameClass:
    game = RiskGameClass(send_data_function=AsyncMock(), players_count=players_count)
    game.current_turn = 1
    game.game_state = RiskGameState.SELECTACTION
    game.attacked_this_turn = False
    return game


def _force_hands(game: RiskGameClass, p1_asia: int, p2_asia: int) -> None:
    p1, p2 = game.players_data[0], game.players_data[1]
    p1.clear()
    p2.clear()
    p1.add_continent(RiskContinentModel.ASIA, p1_asia)
    p2.add_continent(RiskContinentModel.ASIA, p2_asia)


def _dice_sequence(attacker_rolls, defender_rolls):
    calls = {"n": 0}

    def _fake(count: int, bonus: int = 0):
        calls["n"] += 1
        source = attacker_rolls if calls["n"] % 2 == 1 else defender_rolls
        return list(source)[:count]

    return _fake


class TestRiskRulebook(unittest.TestCase):
    def test_two_player_setup_gives_second_player_extra_continent_card(self):
        game = _new_game(players_count=2)
        self.assertEqual(game.players_data[0].total_continents(), 3)
        self.assertEqual(game.players_data[1].total_continents(), 4)
        self.assertEqual(len(game.players_data[0].strategies), 3)
        self.assertEqual(len(game.players_data[1].strategies), 4)

    def test_four_player_setup_keeps_three_continent_cards_each(self):
        game = _new_game(players_count=4)
        for player in game.players_data:
            self.assertEqual(player.total_continents(), 3)
        self.assertEqual(len(game.players_data[0].strategies), 3)
        for player in game.players_data[1:]:
            self.assertEqual(len(player.strategies), 4)

    def test_defender_lost_continent_cards_are_captured_by_attacker(self):
        async def _run():
            game = _new_game()
            _force_hands(game, p1_asia=3, p2_asia=2)
            self.assertTrue(game.attack_handler.declare_war(RiskContinentModel.ASIA, RiskContinentModel.ASIA, 2))
            game.game_state = RiskGameState.ATTACKERARMY
            await game.recieve_data(commands.AttackerArmy, {"data": {"count": 0}}, 1)
            with patch(
                "Entities.Games.Risk.Handlers.risk_attack_handler._roll_sorted_dice",
                side_effect=_dice_sequence([6, 6, 6], [1, 1]),
            ):
                result = await game.recieve_data(commands.DefenderArmy, {"data": {"count": 0}}, 2)

            self.assertEqual(result["defender_continent_losses"], 2)
            self.assertEqual(result["captured_cards"], 2)
            self.assertEqual(result["captured_continent"], "Asia")
            self.assertTrue(result["conquered"])
            self.assertFalse(result["battle_continues"])
            self.assertEqual(game.players_data[0].continents["Asia"], 5)
            self.assertEqual(game.players_data[1].continents["Asia"], 0)
            self.assertEqual(game.get_user_private_game_data(0)["continents"]["Asia"], 5)

        asyncio.run(_run())

    def test_attacker_lost_continent_cards_return_to_table(self):
        async def _run():
            game = _new_game()
            _force_hands(game, p1_asia=3, p2_asia=2)
            self.assertTrue(game.attack_handler.declare_war(RiskContinentModel.ASIA, RiskContinentModel.ASIA, 2))
            game.game_state = RiskGameState.ATTACKERARMY
            await game.recieve_data(commands.AttackerArmy, {"data": {"count": 0}}, 1)
            with patch(
                "Entities.Games.Risk.Handlers.risk_attack_handler._roll_sorted_dice",
                side_effect=_dice_sequence([1, 1, 1], [6, 6]),
            ):
                result = await game.recieve_data(commands.DefenderArmy, {"data": {"count": 0}}, 2)

            self.assertEqual(result["attacker_continent_losses"], 2)
            self.assertEqual(result["captured_cards"], 0)
            self.assertEqual(result["returned_continents_count"], 2)
            self.assertEqual(game.players_data[0].continents["Asia"], 1)
            self.assertEqual(game.players_data[1].continents["Asia"], 2)

        asyncio.run(_run())

    def test_captured_card_is_not_active_in_same_continent_battle(self):
        async def _run():
            game = _new_game()
            _force_hands(game, p1_asia=1, p2_asia=3)
            self.assertTrue(game.attack_handler.declare_war(RiskContinentModel.ASIA, RiskContinentModel.ASIA, 2))
            game.game_state = RiskGameState.ATTACKERARMY
            await game.recieve_data(commands.AttackerArmy, {"data": {"count": 0}}, 1)
            with patch(
                "Entities.Games.Risk.Handlers.risk_attack_handler._roll_sorted_dice",
                side_effect=_dice_sequence([6], [1, 1]),
            ):
                first = await game.recieve_data(commands.DefenderArmy, {"data": {"count": 0}}, 2)

            self.assertEqual(first["captured_cards"], 1)
            self.assertEqual(game.players_data[0].continents["Asia"], 2)
            self.assertEqual(game.attack_handler.source_active_cards, 1)
            self.assertEqual(game.attack_handler.target_active_cards, 2)
            self.assertTrue(first["battle_continues"])

            with patch(
                "Entities.Games.Risk.Handlers.risk_attack_handler._roll_sorted_dice",
                side_effect=_dice_sequence([6], [1, 1]),
            ):
                second = await game.recieve_data(commands.Attack, {"data": {}}, 1)

            # Captured card from round 1 must not add a die in round 2.
            self.assertEqual(len(second["attacker_dice"]), 1)
            self.assertEqual(second["captured_cards"], 1)
            self.assertEqual(game.players_data[0].continents["Asia"], 3)

        asyncio.run(_run())

    def test_defender_cancel_without_cancel_card_is_rejected(self):
        async def _run():
            game = _new_game()
            _force_hands(game, p1_asia=3, p2_asia=2)
            self.assertTrue(game.attack_handler.declare_war(RiskContinentModel.ASIA, RiskContinentModel.ASIA, 2))
            game.game_state = RiskGameState.ATTACKERARMY
            await game.recieve_data(commands.AttackerArmy, {"data": {"count": 0}}, 1)

            payload = {"id": commands.DefenderArmy, "data": {"count": 0, "cancel": True}}
            self.assertFalse(game.check_authority(payload, 2))
            result = await game.recieve_data(commands.DefenderArmy, payload, 2)
            self.assertIsNone(result)
            self.assertTrue(game.attack_handler.is_attack_active)
            self.assertEqual(game.players_data[1].continents["Asia"], 2)

        asyncio.run(_run())

    def test_attacker_can_stop_attack_even_when_holding_cancel_card(self):
        async def _run():
            game = _new_game()
            _force_hands(game, p1_asia=1, p2_asia=3)
            game.players_data[0].add_strategy(RiskStrategyModel.CANCEL)
            self.assertTrue(game.attack_handler.declare_war(RiskContinentModel.ASIA, RiskContinentModel.ASIA, 2))
            game.game_state = RiskGameState.ATTACKERARMY
            await game.recieve_data(commands.AttackerArmy, {"data": {"count": 0}}, 1)
            with patch(
                "Entities.Games.Risk.Handlers.risk_attack_handler._roll_sorted_dice",
                side_effect=_dice_sequence([6], [1, 1]),
            ):
                first = await game.recieve_data(commands.DefenderArmy, {"data": {"count": 0}}, 2)
            self.assertTrue(first["battle_continues"])
            self.assertEqual(game.game_state, RiskGameState.ATTACK)

            payload = {"id": commands.Cancel_Attack, "data": {}}
            self.assertTrue(game.check_authority(payload, 1))
            stopped = await game.recieve_data(commands.Cancel_Attack, payload, 1)
            self.assertTrue(stopped["stopped"])
            self.assertFalse(game.attack_handler.is_attack_active)
            self.assertEqual(game.game_state, RiskGameState.SELECTACTION)

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
