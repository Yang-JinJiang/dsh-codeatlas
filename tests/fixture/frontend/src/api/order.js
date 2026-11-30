import request from '@/utils/request'

export function createOrder(data) {
  return request({
    url: '/api/order/create',
    method: 'post',
    data,
  })
}

export function getOrderDetail(id) {
  return request({
    url: `/api/order/detail`,
    method: 'get',
    params: { id },
  })
}

export function cancelOrder(id) {
  return request({
    url: '/api/order/cancel',
    method: 'post',
    params: { id },
  })
}
