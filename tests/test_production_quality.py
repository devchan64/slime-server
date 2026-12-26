"""공방의 품질 경계와 견적 단계의 재고 보존."""

from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from app import postgres_game_production as production, rule_codes
from app.rule_errors import RuleError


class ProductionQualityTests(TestCase):
    def setUp(self):
        self.part = dict(materialId="fiber", source="refined_material", quantity=2,
                         allowedMaterialIds=["fiber", "silk"], contributionWeight=1)
        policy = dict(version=1, gradeScores=dict(low=1, medium=2),
                      secondLevelThreshold=dict(numerator=3, denominator=2))
        perf = dict(usage="material", version=2, levels={"1": {}, "2": {}})
        rules = {"level-policy": policy, "performance": dict(items=dict(cloth=perf))}
        catalog = dict(refinedMaterials=dict(fiber=dict(grade="low"), silk=dict(grade="medium")))
        self.enterContext(patch.object(production, "policies", return_value=rules))
        self.enterContext(patch.object(production, "catalog", return_value=catalog))
        self.enterContext(patch.object(production, "slots", return_value=(1, [self.part])))

    def test_exact_threshold_and_default_material(self):
        materials = [SimpleNamespace(materialId=item, quantity=1) for item in ("silk", "fiber")]
        quote = production.select({}, "material", "cloth", {}, 1, materials, None)
        result = quote["productionResult"]
        self.assertEqual(result["quality"], dict(numerator=3, denominator=2))
        self.assertEqual(result["itemLevel"], 2)
        default = production.select({}, "material", "cloth", {}, 1, None, None)
        self.assertEqual(default["productionResult"]["itemLevel"], 1)

    def test_zero_weight_keeps_materials_without_performance(self):
        self.part["contributionWeight"] = 0
        quote = production.select({}, "material", "cloth", {}, 1, None, None)
        self.assertNotIn("productionResult", quote)
        self.assertEqual(quote["requiredMaterials"], [dict(materialId="fiber", quantity=2)])

    def test_insufficient_batch_rejects_without_consumption(self):
        self.part["source"] = "production_batch"
        batch = dict(batchId="a", quantity=1, productionResult=dict(productId="fiber", usage="material"))
        data = dict(productionBatches=[batch])
        before = deepcopy(data)
        with self.assertRaises(RuleError) as error:
            production.select(data, "material", "cloth", {}, 1, None, [SimpleNamespace(batchId="a", quantity=2)])
        self.assertEqual(error.exception.code, rule_codes.INVALID_RECIPE)
        self.assertEqual(data, before)
