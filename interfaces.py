"""Executor interface for the TwoReverseCandle strategy."""
from BusinessLogic.interfaces.ILogic_Interface import ILogicInterface
from .Logic.two_reverse_candle import LogicTwoReverseCandle


class LogicTwoReverseCandleInterface(ILogicInterface):
    def __init__(self):
        self.obj_logic = None

    def create(self, args, broker_utility_manager, quotes_utility):
        print("Creating TwoReverseCandle Logic Object")
        self.obj_logic = LogicTwoReverseCandle(args, broker_utility_manager, quotes_utility)

    def wait_for_completion(self):
        if self.obj_logic is not None:
            self.obj_logic.get_thread_info().join()

    def force_close_open_trade(self):
        if self.obj_logic is not None:
            self.obj_logic.force_close_open_trade()

    def get_broker_utility(self):
        if self.obj_logic is None:
            raise RuntimeError("TwoReverseCandle logic has not been created")
        return self.obj_logic.get_broker_utility()
