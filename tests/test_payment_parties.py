import sys
import unittest
from datetime import date
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'bridge'))
from doc_check import payment_problem, contract_facts

class PaymentPartyTests(unittest.TestCase):
    deal = {'customerCompany': 'ТОО «Строй Инвест»', 'ourCompany': 'Entryx', 'customerAdvanceSum': '3600000'}
    def payment(self, payer='ТОО «Строй Инвест»', receiver='ТОО «ENTRYX»', value='3 600 000,00'):
        return f'Платёжное поручение №7\nПлательщик: {payer}\nБенефициар: {receiver}\nСумма: {value}'
    def test_outgoing_payment_cannot_close_customer_advance(self):
        self.assertIn('не оплата нам', payment_problem(self.payment('ТОО «ENTRYX»', 'Завод Гладиум'), 'customer_advance_payment', self.deal))
    def test_another_customer_cannot_pay_this_deal_silently(self):
        self.assertIn('Плательщик', payment_problem(self.payment('ТОО «Другой заказчик»'), 'customer_advance_payment', self.deal))
    def test_beneficiary_and_exact_amount_are_required(self):
        self.assertEqual(payment_problem(self.payment(), 'customer_advance_payment', self.deal), '')
        self.assertIn('нет суммы', payment_problem(self.payment(value='13 600 000')+'\nНазначение: аванс 3 600 000', 'customer_advance_payment', self.deal))
    def test_party_order_and_multiline_names(self):
        text='Получатель:\nТОО «ENTRYX»\nБИН: 123456789012\nПлательщик:\nТОО «Строй Инвест»\nСумма: 3 600 000,00'
        self.assertEqual(payment_problem(text, 'customer_advance_payment', self.deal), '')
    def test_missing_customer_or_recipient_needs_review(self):
        self.assertIn('юрлицо заказчика', payment_problem(self.payment(), 'customer_advance_payment', {'customerAdvanceSum': '3600000'}))
        self.assertIn('определить получателя', payment_problem('ENTRYX\nСумма: 3 600 000', 'customer_advance_payment', self.deal))
    def test_customer_is_taken_from_contract_parties(self):
        self.assertEqual(contract_facts('ТОО «Строй Инвест», именуемое Покупатель, и ТОО «Entryx», именуемое Поставщик.', date(2026,12,8))["prefill"]['customerCompany'], 'ТОО «Строй Инвест»')
    def test_bank_is_not_the_beneficiary(self):
        self.assertIn('не оплата нам', payment_problem(self.payment(receiver='Завод')+'\nБанк бенефициара: ENTRYX', 'customer_advance_payment', self.deal))
    def test_decimal_money_does_not_round_away_kopeks(self):
        self.assertIn('нет суммы', payment_problem(self.payment(value='3 600 000,01'), 'customer_advance_payment', self.deal))

if __name__ == '__main__':
    unittest.main()
