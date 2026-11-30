<template>
  <div class="order-create">
    <el-form :model="form">
      <el-form-item label="商品">
        <el-input v-model="form.skuId" />
      </el-form-item>
      <el-form-item label="数量">
        <el-input-number v-model="form.qty" />
      </el-form-item>
      <el-button type="primary" @click="submit">提交订单</el-button>
    </el-form>
  </div>
</template>

<script setup>
import { reactive } from 'vue'
import { createOrder } from '@/api/order'

const form = reactive({ skuId: '', qty: 1 })

async function submit() {
  await createOrder(form)
}
</script>
