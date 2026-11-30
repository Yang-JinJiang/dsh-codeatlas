<template>
  <div class="order-detail">
    <el-descriptions :column="2">
      <el-descriptions-item label="订单号">{{ detail.id }}</el-descriptions-item>
      <el-descriptions-item label="状态">{{ detail.status }}</el-descriptions-item>
    </el-descriptions>
    <OrderTimeline :order-id="detail.id" />
    <el-button @click="onCancel">取消订单</el-button>
  </div>
</template>

<script setup>
import { ref, onMounted } from 'vue'
import OrderTimeline from '@/components/order/OrderTimeline.vue'
import { getOrderDetail, cancelOrder } from '@/api/order'

const detail = ref({})

onMounted(async () => {
  detail.value = await getOrderDetail(1)
})

async function onCancel() {
  await cancelOrder(detail.value.id)
}
</script>
